import tempfile
import unittest
from pathlib import Path

from mnms.demand import BaseDemandManager, User
from mnms.flow.MFD import MFDFlowMotor, Reservoir
from mnms.generation.layers import generate_grid_origin_destination_layer, generate_layer_from_roads
from mnms.generation.roads import generate_manhattan_road
from mnms.graph.layers import MultiLayerGraph
from mnms.mobility_service.personal_vehicle import PersonalMobilityService
from mnms.simulation import Supervisor
from mnms.time import Dt, Time
from mnms.tools.exceptions import SupervisorStateError
from mnms.tools.observer import CSVUserObserver, CSVVehicleObserver
from mnms.travel_decision.dummy import DummyDecisionModel
from mnms.vehicles.manager import VehicleManager


def create_supervisor(dir_results: Path) -> Supervisor:
    """Create a supervisor for a single user going through a Manhattan grid with a personal car,
    writing all its outputs in the given directory.
    """
    road_db = generate_manhattan_road(3, 100)

    personal_car = PersonalMobilityService()
    personal_car.attach_vehicle_observer(CSVVehicleObserver(dir_results / "veh.csv"))
    car_layer = generate_layer_from_roads(road_db, 'CAR', mobility_services=[personal_car])

    odlayer = generate_grid_origin_destination_layer(0, 0, 300, 300, 3, 3)
    mlgraph = MultiLayerGraph([car_layer], odlayer, 1e-3)

    demand = BaseDemandManager([User("U0", [0, 0], [1000, 1000], Time("07:00:00"))])
    demand.add_user_observer(CSVUserObserver(dir_results / 'user.csv'))

    decision_model = DummyDecisionModel(mlgraph, outfile=dir_results / "path.csv")

    flow_motor = MFDFlowMotor(outfile=dir_results / "flow.csv")
    flow_motor.add_reservoir(Reservoir(road_db.zones["RES"], ['CAR'], lambda dacc: {'CAR': 3}))

    return Supervisor(mlgraph, demand, flow_motor, decision_model, outfile=str(dir_results / "costs.csv"))


class TestStepByStep(unittest.TestCase):

    def setUp(self):
        self.temp_dir_results = tempfile.TemporaryDirectory()
        self.dir_results = Path(self.temp_dir_results.name)
        self.flow_dt = Dt(seconds=10)


    def tearDown(self):
        self.temp_dir_results.cleanup()
        VehicleManager.empty()


    def test_same_results_as_full_run(self):
        dir_full_run = self.dir_results / "full_run"
        dir_full_run.mkdir()
        create_supervisor(dir_full_run).run(Time("07:00:00"), Time("07:03:00"), self.flow_dt, 10)

        dir_step_by_step = self.dir_results / "step_by_step"
        dir_step_by_step.mkdir()
        supervisor = create_supervisor(dir_step_by_step)
        supervisor.initialize(Time("07:00:00"), self.flow_dt)
        try:
            while supervisor.tcurrent < Time("07:03:00"):
                supervisor.run_one_affectation_step(10)
        finally:
            supervisor.finalize()

        def assert_identical_files(file_name: str) -> None:
            lines_full_run = (dir_full_run / file_name).read_text().splitlines()
            lines_step_by_step = (dir_step_by_step / file_name).read_text().splitlines()
            self.assertGreater(len(lines_full_run), 1, f'{dir_full_run / file_name} contains no data')
            self.assertListEqual(lines_full_run, lines_step_by_step)

        assert_identical_files("veh.csv")
        assert_identical_files("user.csv")
        assert_identical_files("path.csv")
        assert_identical_files("flow.csv")
        assert_identical_files("costs.csv")


    def test_state_variables(self):
        supervisor = create_supervisor(self.dir_results)
        try:
            supervisor.initialize(Time("07:00:00"), self.flow_dt)
            self.assertEqual(supervisor.flow_dt, self.flow_dt)
            self.assertEqual(supervisor.tcurrent, Time("07:00:00"))
            self.assertEqual(supervisor.affectation_step, 0)
            self.assertEqual(supervisor.flow_step, 0)

            supervisor.run_one_affectation_step(10)
            self.assertEqual(supervisor.tcurrent, Time("07:01:40"))
            self.assertEqual(supervisor.affectation_step, 1)
            self.assertEqual(supervisor.flow_step, 10)

            # The affectation factor may change from one affectation step to another.
            supervisor.run_one_affectation_step(3)
            self.assertEqual(supervisor.tcurrent, Time("07:02:10"))
            self.assertEqual(supervisor.affectation_step, 2)
            self.assertEqual(supervisor.flow_step, 13)

            # Re-initialization is allowed only with consistent parameters.
            with self.assertRaises(SupervisorStateError):
                supervisor.initialize(Time("07:00:00"), self.flow_dt)
            with self.assertRaises(SupervisorStateError):
                supervisor.initialize(Time("07:02:10"), Dt(seconds=20))
        finally:
            supervisor.finalize()


    def test_not_initialized(self):
        supervisor = create_supervisor(self.dir_results)
        try:
            with self.assertRaises(SupervisorStateError):
                _ = supervisor.flow_dt
            with self.assertRaises(SupervisorStateError):
                _ = supervisor.tcurrent
            with self.assertRaises(SupervisorStateError):
                _ = supervisor.affectation_step
            with self.assertRaises(SupervisorStateError):
                _ = supervisor.flow_step
            with self.assertRaises(SupervisorStateError):
                supervisor.run_one_affectation_step(10)
            self.assertIsNone(supervisor.create_crash_report()["time"])
        finally:
            supervisor.finalize()


    def test_finalized(self):
        supervisor = create_supervisor(self.dir_results)
        supervisor.initialize(Time("07:00:00"), self.flow_dt)
        try:
            supervisor.run_one_affectation_step(10)
        finally:
            supervisor.finalize()

        # State variables remain readable...
        self.assertEqual(supervisor.tcurrent, Time("07:01:40"))
        self.assertEqual(supervisor.affectation_step, 1)

        # ... but the supervisor cannot be used anymore.
        with self.assertRaises(SupervisorStateError):
            supervisor.initialize(Time("07:01:40"), self.flow_dt)
        with self.assertRaises(SupervisorStateError):
            supervisor.run_one_affectation_step(10)
        with self.assertRaises(SupervisorStateError):
            supervisor.take_snapshot(str(self.dir_results))
        with self.assertRaises(SupervisorStateError):
            supervisor.finalize()
