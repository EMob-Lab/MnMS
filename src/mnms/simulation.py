import csv
import json
import traceback
from math import ceil
from time import time
from typing import Any, TypedDict

import dill as pickle
import dill.detect
from hipop.graph import OrientedGraph, dict_to_graph, dict_to_link, dict_to_node, graph_to_dict

from mnms.demand import User
from mnms.demand.manager import AbstractDemandManager
from mnms.flow.abstract import AbstractMFDFlowMotor
from mnms.flow.user_flow import UserFlow
from mnms.graph.layers import MultiLayerGraph
from mnms.log import LOGLEVEL, attach_log_file, create_logger
from mnms.mobility_service.public_transport import PublicTransportMobilityService
from mnms.time import Dt, Time
from mnms.tools.exceptions import SupervisorStateError
from mnms.tools.progress import ProgressBar
from mnms.travel_decision.abstract import AbstractDecisionModel, Event
from mnms.vehicles.manager import VehicleManager
from mnms.vehicles.veh_type import Vehicle

log = create_logger(__name__)


class CrashReport(TypedDict):
    """Information about an error raised during a simulation run,
    as returned by Supervisor.create_crash_report().
    """
    time: str | None
    affectation_step: int | None
    flow_step: int | None
    error: str


class _SimulationState:
    """State variables controlling the simulation."""

    def __init__(self, *, flow_dt: Dt, tstart: Time) -> None:
        self.flow_dt = flow_dt
        self.tcurrent = tstart
        self.affectation_step = 0
        self.flow_step = 0


class Supervisor:
    """Main class to launch a simulation.

    Examples of usage:
    -------------

    Full run (initialization, simulation loop and finalization in one call):

        supervisor = Supervisor(...)
        supervisor.run(Time('07:00:00'), Time('08:00:00'), ...)

    Step-by-step mode (custom stop condition, extra operations between affectation steps...):

        supervisor = Supervisor(...)
        supervisor.initialize(Time('07:00:00'), ...)
        try:
            while supervisor.tcurrent < Time('08:00:00'):  # Any custom stop condition can be used here.
                supervisor.run_one_affectation_step(...)
        finally:
            supervisor.finalize()  # Mandatory: writes the remaining results and closes the output files.

    Snapshot (save the simulation state at the end of a run, then resume it later):

        supervisor.run(Time('07:00:00'), Time('07:30:00'), ..., snapshot=True, snapshot_folder='out')
        ...
        supervisor = load_snaphshot('out/snapshot')
        supervisor.run(Time('07:30:00'), Time('08:00:00'), ...)

    A Supervisor instance cannot be used anymore once finalized (run() finalizes it automatically).
    """

    def __init__(self,
                 graph: MultiLayerGraph,
                 demand: AbstractDemandManager,
                 flow_motor: AbstractMFDFlowMotor,
                 decision_model: AbstractDecisionModel,
                 user_flow: UserFlow | None = None,
                 outfile: str | None = None,
                 logfile: str | None = None,
                 loglevel: int = LOGLEVEL.WARNING) -> None:
        """Create a supervisor, which aggregates the simulation modules.

        Args:
            -graph: The multi layer graph
            -demand: The demand manager
            -flow_motor: The flow motor
            -decision_model: The decision model
            -user_flow: The user flow motor
            -outfile: If not None write in the outfile at each time step the cost
                      of each link in the multi layer graph
            -logfile: file where simulation log should be printed
            -loglevel: level of log to print
        """

        self._mlgraph: MultiLayerGraph = graph
        self._demand: AbstractDemandManager = demand
        self._flow_motor: AbstractMFDFlowMotor = flow_motor

        self._decision_model:AbstractDecisionModel = decision_model
        if user_flow is None:
            self._user_flow: UserFlow = UserFlow()
        else:
            self._user_flow = user_flow

        self._init_graph()
        self._flow_motor.set_graph(graph)
        self._user_flow.set_graph(graph)

        self._simulation_state: _SimulationState | None = None
        self._has_been_finalized = False

        self._outfilename = outfile
        if outfile is None:
            self._write = False
        else:
            self._write = True
            self._outfile = open(outfile, "w")
            self._csvhandler = csv.writer(self._outfile, delimiter=';', quotechar='|')
            self._csvhandler.writerow(['AFFECTATION_STEP', 'TIME', 'ID', 'MOBILITY_SERVICE', 'COSTS'])

        if logfile is not None:
            attach_log_file(logfile, loglevel)


    def __getstate__(self) -> dict[str, Any]:

        state = self.__dict__.copy()

        if self._write == True:
            if '_outfile' in state:
                del state['_outfile']
            if '_csvhandler' in state:
                del state['_csvhandler']

        return state


    def __setstate__(self, state: dict[str, Any]) -> None:

        self.__dict__.update(state)

        if self._write == True:
            self._outfile = open(self._outfilename, "w")
            self._csvhandler = csv.writer(self._outfile, delimiter=';', quotechar='|')
            self._csvhandler.writerow(['AFFECTATION_STEP', 'TIME', 'ID', 'MOBILITY_SERVICE', 'COSTS'])


    def _init_graph(self) -> None:
        """Method to initialize the multilayer graph of the supervisor.
        A map associating each mobility service of the graph to the corresponding
        layer is built. Timetables of the PublicTransportLayer objects of the graph
        are initialized.
        """
        self._mlgraph.construct_layer_service_mapping()
        for layer in self._mlgraph.layers.values():
            layer.initialize()


    @property
    def flow_dt(self) -> Dt:
        """Simulation flow time step. Constant during a given simulation.

        Raises:
            -SupervisorStateError if simulation state variables have not been initialized yet.
        """
        return self._fetch_sim_state().flow_dt.copy() # Defensive copy, as Dt is not immutable.


    @property
    def tcurrent(self) -> Time:
        """Current simulation time. Incremented by flow_dt at each flow step (inner simulation loop),
        hence by flow_dt * affectation_factor at each affectation step (outer simulation loop).

        Raises:
            -SupervisorStateError if simulation state variables have not been initialized yet.
        """
        return self._fetch_sim_state().tcurrent.copy() # Defensive copy, as Time is not immutable.


    @property
    def affectation_step(self) -> int:
        """Current affectation step.

        Raises:
            -SupervisorStateError if simulation state variables have not been initialized yet.
        """
        return self._fetch_sim_state().affectation_step


    @property
    def flow_step(self) -> int:
        """Current flow step.

        Raises:
            -SupervisorStateError if simulation state variables have not been initialized yet.
        """
        return self._fetch_sim_state().flow_step


    def _fetch_sim_state(self) -> _SimulationState:
        """Return the simulation state variables, ensuring they have been initialized beforehand.

        Raises:
            -SupervisorStateError if the simulation state variables have not been initialized beforehand.
        """
        if self._simulation_state is None:
            raise SupervisorStateError('Simulation state variables not initialized yet.')
        return self._simulation_state


    def _ensure_not_finalized(self) -> None:
        """Ensure that finalize() has not been called yet.

        Raises:
            -SupervisorStateError if finalize() has already been called.
        """
        if self._has_been_finalized:
            raise SupervisorStateError('Supervisor already finalized.')


    def initialize(self, tstart: Time, flow_dt: Dt, seed: int | None = None) -> None:
        """Method that initializes the simulation by initializing the simulation state variables,
        propagating them to the different modules, and initializing the costs on the multilayer graph.

        Pre-existing state variables may exist from a previous run, for example
        if the Supervisor instance is reloaded from a snapshot. In that case,
        this method also checks that the pre-existing state variables are compatible
        with the given ones.

        self._simulation_state is guaranteed to be initialized when this method returns.

        Args:
            -tstart: start time of the simulation
            -flow_dt: the simulation flow time step
            -seed: seed of the simulation
        Raises:
            -SupervisorStateError if pre-existing state variables do exist,
             and if they are incompatible with the given parameters.
            -SupervisorStateError if finalize() has already been called.
        """

        self._ensure_not_finalized()

        if self._simulation_state is None:
            is_first_initialization = True
            self._simulation_state = _SimulationState(
                tstart=tstart,
                flow_dt=flow_dt,
            )
        else:
            is_first_initialization = False

            # Check pre-existing state variables against what is received in input of the method.
            sim_state = self._simulation_state
            sim_state_consistency_issue_encountered = False
            if flow_dt != sim_state.flow_dt:
                sim_state_consistency_issue_encountered = True
                log.error(
                    'flow_dt must not change for a given simulation '
                    f'(previous value = {sim_state.flow_dt}, new value = {flow_dt})'
                )
            if tstart != sim_state.tcurrent:
                sim_state_consistency_issue_encountered = True
                log.error(
                    f'The current timestamp of the simulation ({sim_state.tcurrent}) is different '
                    f'from the start timestamp that has been provided ({tstart}), simulation is not possible.'
                )
            if sim_state_consistency_issue_encountered:
                raise SupervisorStateError(
                    'Simulation parameters inconsistent with the ones previously used with this supervisor. '
                    'Details in the simulation log.'
                )

        for layer in self._mlgraph.layers.values():
            for service in layer.mobility_services.values():
                service.set_time(tstart)

        if is_first_initialization:
            self._mlgraph.initialize_costs(self._user_flow._walk_speed)

        self._flow_motor.set_time(tstart)
        self._flow_motor.initialize()

        self._user_flow.set_time(tstart)

        self._mlgraph.dynamic_space_sharing.set_cost(self._decision_model._cost)

        # Set the seed for all modules that can be stochastic
        # NB: for now, that's only the decision model
        if seed is not None:
            self._decision_model.set_random_seed(seed)


    def finalize(self) -> None:
        """Method that finalizes the simulation by closing open files, and cleaning
        class attributes.

        Raises:
            -SupervisorStateError if finalize() has already been called.
        """
        self._ensure_not_finalized()
        self._has_been_finalized = True

        self._flow_motor.finalize()

        if self._user_flow._write:
            self._user_flow.write_result()
        self._user_flow.finalize()

        if self._decision_model._write:
            self._decision_model._outfile.close()

        if self._write:
            self._outfile.close()

        if self._demand:
            for obs in self._demand._observers:
                obs.finish()

        for layer in self._mlgraph.layers.values():
            for mservice in layer.mobility_services.values():
                if mservice._observer is not None:
                    mservice._observer.finish()

        # Clean the class attributes
        VehicleManager.empty()
        Vehicle.reset_counter()


    def _call_planning(self, tcurrent: Time) -> None:
        """Calls the (re)planning module and measures execution time.

        Args:
            -tcurrent: current simulation time
        """
        log.info('Launch (re)planning...')
        start = time()
        self._decision_model(tcurrent)
        end = time()
        log.info(f'(Re)planning done in [{end - start:.5} s]')


    def _call_update_graph(self, threshold: float) -> None:
        """Calls the graph update and measures execution time.
        """
        log.info(' Updating graph...')
        start = time()
        self._flow_motor.update_graph(threshold)
        end = time()
        log.info(f' Update graph done in [{end-start:.5} s]')


    def _call_update_mobility_services(self, flow_dt: Dt) -> None:
        """Calls the update method of all mobility services and measures the execution
        times.

        Args:
            -flow_dt: the simulation flow time step
        """
        for layer in self._mlgraph.layers.values():
            for mservice in layer.mobility_services.values():
                log.info(f' Update mobility service {mservice.id}...')
                start = time()
                mservice.update(flow_dt)
                mservice.update_time(flow_dt)
                end = time()
                log.info(f' Update mobility service {mservice.id} done in [{end-start:.5} s]')


    def _call_user_flow_step(self, flow_dt: Dt, users_step: list[User]) -> list[User]:
        """Calls the user flow step and measures execution time.

        Args:
            -flow_dt: the simulation flow time step
            -users_step: list of users who departed during this flow step

        Returns:
            -users_reach_dt_answer: list of users who undergone a match failure
        """
        log.info(' Launch user flow step...')
        start = time()
        users_reach_dt_answer = self._user_flow.step(flow_dt, users_step)
        self._user_flow.update_time(flow_dt)
        end = time()
        log.info(f' User flow step done [{end - start:.5} s]')
        return users_reach_dt_answer


    def _call_matching_mobility_services(self, new_users: list[User], flow_dt: Dt) -> None:
        """Calls the matching for all mobility services and measures execution times.

        Args:
            -new_users: users who depart during this affectation step but have not
                        yet been taken into account by the UserFlow object
            -flow_dt: the flow time step
        """
        for layer in self._mlgraph.layers.values():
            for ms in layer.mobility_services.values():
                log.info(f' Perform matching for mobility service {ms.id}...')
                start = time()
                ms.launch_matching(new_users, self._user_flow, self._decision_model, flow_dt)
                end = time()
                log.info(f' Matching for mobility service {ms.id} done in [{end - start:.5} s]')


    def _call_flow_motor_step(self, flow_dt: Dt) -> None:
        """Calls the flow motor step and measures execution time.

        Args:
            -flow_dt: the fow time step
        """
        log.info(' Launch flow motor step...')
        start = time()
        self._flow_motor.step(flow_dt)
        self._flow_motor.update_time(flow_dt)
        end = time()
        log.info(f' Flow motor step done in [{end - start:.5} s]')


    def _step_dynamic_space_sharing(self, tcurrent: Time) -> None:
        """Calls the dynamic space sharing update and reroutes vehicles impacted by
        the modification of available links.

        Args:
            -tcurrent: current simulation time
        """
        # Call the dynamic space sharing update to unban and ban links when relevant, and reroute
        # vehicles consequently
        self._mlgraph.dynamic_space_sharing.update(tcurrent, list(VehicleManager._vehicles.values()))


    def _get_new_users(self, tcurrent: Time, principal_dt: Dt) -> list[User]:
        """Gathers/Creates the users who depart during the coming affectation step.

        Args:
            -tcurrent: current simulation time
            -principal_dt: duration of one affectation step

        Returns:
            -new_users: list of users who depart during the coming affectation step
        """
        log.info(f'Getting next departures {tcurrent}->{tcurrent.add_time(principal_dt)} ...')
        new_users: list[User] = []
        if self._demand:
            new_users = self._demand.get_next_departures(tcurrent, tcurrent.add_time(principal_dt))
            self._demand.construct_user_parameters(new_users)
        log.info(f'Getting next departures done: {len(new_users)} new departures')

        return new_users


    def _get_users_step(self, tcurrent: Time, new_users: list[User], flow_dt: Dt) -> tuple[list[User], list[User]]:
        """Gathers the users who depart during the coming simulation flow step.

        Args:
            -tcurrent: current simulation time
            -new_users: list of users who depart during the coming affectation step
            -flow_dt: the simulation flow time step

        Returns:
            -users_step: list of users who depart during the coming simulation flow step
            -remaining_new_users: list of users who depart during the coming affectation step without
                        users who depart during the coming simulation flow step
        """
        if new_users == []:
            return [], []
        next_time = tcurrent.add_time(flow_dt)
        iter_new_users = iter(new_users)
        u = next(iter_new_users)
        users_step = []
        remaining_new_users = new_users.copy()
        try:
            while tcurrent <= u.departure_time < next_time:
                users_step.append(u)
                remaining_new_users.remove(u)
                u = next(iter_new_users)
        except StopIteration:
            pass
        return users_step, remaining_new_users


    def run(self, tstart: Time, tend: Time, flow_dt: Dt, affectation_factor: int, update_graph_threshold: float = 0.,
            seed: int | None = None, snapshot: bool = False, snapshot_folder: str = '') -> None:
        """Launch a full simulation.

        Args:
            -tstart: simulation start time
            -tend: simulation end time
            -flow_dt: the simulation flow time step
            -affectation_factor: the number of simulation flow time step (i.e. the number of inner loop iterations)
             per affectation time step (i.e. per outer loop iteration)
            -update_graph_threshold: threshold on the speed variation below which costs on the graph links are not updated
            -seed: seed of the simulation
            -snapshot: indicates whether a snapshot is taken at the end of the simulation
        """
        log.info(f'Start run from {tstart} to {tend}')

        # Initializations
        self.initialize(tstart, flow_dt, seed)
        sim_state = self._fetch_sim_state()

        progress = ProgressBar(ceil((tend-tstart).to_seconds()/(flow_dt.to_seconds()*affectation_factor)))

        # Main loop (aka. outer simulation loop)
        try:
            while sim_state.tcurrent < tend:
                progress.update()
                progress.show()
                self.run_one_affectation_step(affectation_factor, update_graph_threshold)

            if snapshot:
                self.take_snapshot(snapshot_folder)

        finally:

            # Finalize simulation
            # FIXME Output files are currently opened in the constructors of the Supervisor
            # and of the objects it aggregates (observers, decision model, flow motor...).
            # It would be better to open them only in Supervisor.initialize(),
            # so that Supervisor.run() becomes responsible for both opening and closing them.
            self.finalize()

        # Finalize progress bar
        progress.update()
        progress.show()
        progress.end()


    def run_one_affectation_step(self, affectation_factor: int, update_graph_threshold: float = 0.) -> None:
        """Execute 1 iteration of the outer simulation loop.

        Args:
            -affectation_factor: the number of simulation flow time step (i.e. the number of inner loop iterations)
             for the current affectation step (i.e. the current outer loop iteration)
            -update_graph_threshold: threshold on the speed variation below which costs on the graph links are not updated
        Raises:
            -SupervisorStateError if simulation state variables have not been initialized yet.
            -SupervisorStateError if finalize() has already been called.
        """

        self._ensure_not_finalized()
        sim_state = self._fetch_sim_state()
        log.info(f'Current time: {sim_state.tcurrent}, affectation step: {sim_state.affectation_step}')

        ## Get all departures during the next principal_dt and add the ones
        ## with no forced path in the list of users about to plan their journey
        new_users = self._get_new_users(sim_state.tcurrent, sim_state.flow_dt * affectation_factor)
        new_users_for_planning = []
        for u in new_users:
            if u.path is None:
                new_users_for_planning.append(u)
            else:
                self._decision_model.manage_forced_initial_path(u)
        self._decision_model.add_users_for_planning(new_users_for_planning, [Event.DEPARTURE]*len(new_users_for_planning))

        ## Set pickup_dt to infinite for all PT mobility services
        pt_mob_services_names = self._mlgraph.get_all_mobility_services_of_type(PublicTransportMobilityService)
        for user in new_users:
            for pt_ms in pt_mob_services_names:
                user.set_pickup_dt(pt_ms, Dt(hours=24))

        ## Call affectation_factor simulation flow steps (i.e. inner simulation loop).
        for _ in range(affectation_factor):

            # Call the planning module
            self._call_planning(sim_state.tcurrent)

            # Gather users who depart during this flow step
            users_step, new_users = self._get_users_step(sim_state.tcurrent, new_users, sim_state.flow_dt)
            log.info(f'Users step:{users_step}')

            # Call update of all mobility services, update means maintenance
            self._call_update_mobility_services(sim_state.flow_dt)

            # Call user flow step
            users_reach_dt_answer = self._call_user_flow_step(sim_state.flow_dt, users_step)
            self._decision_model.add_users_for_planning(users_reach_dt_answer, [Event.MATCH_FAILURE]*len(users_reach_dt_answer))

            # Call dynamic space sharing step
            self._step_dynamic_space_sharing(sim_state.tcurrent)

            # Call matching for all mobility services
            self._call_matching_mobility_services(new_users, sim_state.flow_dt)

            # Call flow motor step
            self._call_flow_motor_step(sim_state.flow_dt)
            if self._flow_motor._write:
                self._flow_motor.write_result(sim_state.affectation_step, sim_state.flow_step, sim_state.flow_dt)

            # Update current time and current flow step number
            sim_state.tcurrent = sim_state.tcurrent.add_time(sim_state.flow_dt)
            sim_state.flow_step += 1

        ## Call the update graph
        self._call_update_graph(update_graph_threshold)

        if self._write:
            log.info('Writing costs of each link in graph ...')
            start = time()
            t_str = self._flow_motor.time
            for link in self._mlgraph.graph.links.values():
                for mservice, costs in link.costs.items():
                    self._csvhandler.writerow([
                        str(sim_state.affectation_step), t_str, link.id, mservice, costs
                    ])
            end = time()
            log.info(f'Done [{end - start:.5} s]')

        ## Update affectation step number
        log.info('-' * 50)
        sim_state.affectation_step += 1


    def create_crash_report(self) -> CrashReport:
        """Create a report describing the error currently being handled, and the simulation state
        at the time it was raised. Intended to be called from an `except` block.
        """
        sim_state = self._simulation_state
        return {
            "time": None if sim_state is None else str(sim_state.tcurrent),
            "affectation_step": None if sim_state is None else sim_state.affectation_step,
            "flow_step": None if sim_state is None else sim_state.flow_step,
            "error": traceback.format_exc(),
        }


    def take_snapshot(self, snapshot_folder: str) -> None:
        """Save the supervisor and its graph to snapshot files, so that the simulation can be resumed later.

        Args:
            -snapshot_folder: folder where the snapshot files are written
        Raises:
            -SupervisorStateError if finalize() has already been called.
        """

        self._ensure_not_finalized()

        class SetEncoder(json.JSONEncoder):
            def default(self, obj):
                if isinstance(obj, set):
                    return list(obj)
                return json.JSONEncoder.default(self, obj)

        graph_dic = graph_to_dict(self._mlgraph.graph)

        frozen = {}
        frozen['hipop_graph'] = json.dumps(graph_dic, cls=SetEncoder)
        #frozen['supervisor'] = jsonpickle.encode(self)

        if len(snapshot_folder): snapshot_folder = snapshot_folder + '/'

        with open(snapshot_folder + "snapshot.graph", "w") as outfile:
            outfile.write(json.dumps(frozen))

        file = open(snapshot_folder + "snapshot.mnms", 'wb')
    #pickle.dump(self, file)
        #marshal.dump(self,file)

        #with dill.detect.trace():
        pickle.dump(self, file)


def load_snaphshot(snapshot_prefix: str) -> Supervisor:
    class JSONDCoder(json.JSONDecoder):
        def __init__(self):
            json.JSONDecoder.__init__(self, object_hook=JSONDCoder.from_dict)
        @staticmethod
        def from_dict(d):
            if d.get("EXCLUDE_MOVEMENTS", False):
                for v in d["EXCLUDE_MOVEMENTS"]:
                    d["EXCLUDE_MOVEMENTS"][v] = set(d["EXCLUDE_MOVEMENTS"][v])
            return d

    supervisor_file = open(snapshot_prefix + '.mnms', 'rb')
    supervisor = pickle.load(supervisor_file)

    with open(snapshot_prefix + '.graph', 'r') as file:
        frozen = file.read()

    frozen_dict = json.loads(frozen)

    graph_dict = json.loads(frozen_dict['hipop_graph'],cls=JSONDCoder)

    supervisor._mlgraph.graph = dict_to_graph(graph_dict)

    for layer in supervisor._mlgraph.layers:

        layer_graph = OrientedGraph()
        nodes = [n for n in graph_dict['NODES'] if n['LABEL'] == layer]
        for node in nodes:
            dict_to_node(layer_graph, node)

        links = [l for l in graph_dict['LINKS'] if l['LABEL'] == layer]
        for link in links:
            dict_to_link(layer_graph, link)

        supervisor._mlgraph.layers[layer].graph = layer_graph

    return supervisor
