import ast
import tempfile
import unittest
from pathlib import Path

from mnms.demand import BaseDemandManager, User
from mnms.flow.MFD import MFDFlowMotor, Reservoir
from mnms.generation.layers import generate_grid_origin_destination_layer, generate_layer_from_roads
from mnms.generation.roads import generate_manhattan_road
from mnms.graph.layers import MultiLayerGraph
from mnms.mobility_service.personal_vehicle import PersonalMobilityService
from mnms.simulation import Supervisor, load_snaphshot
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


class TestSnapshot(unittest.TestCase):

    def setUp(self):
        self.temp_dir_results = tempfile.TemporaryDirectory()
        self.dir_results = Path(self.temp_dir_results.name)
        self.flow_dt = Dt(seconds=10)


    def tearDown(self):
        self.temp_dir_results.cleanup()
        VehicleManager.empty()


    def test_snapshot(self):
        dir_full_run = self.dir_results / "full_run"
        dir_full_run.mkdir()
        create_supervisor(dir_full_run).run(Time("07:00:00"), Time("07:03:00"), self.flow_dt, 10)

        # First half of the simulation, with a snapshot at the end.
        dir_snapshot = self.dir_results / "snapshot"
        dir_snapshot.mkdir()
        create_supervisor(dir_snapshot).run(Time("07:00:00"), Time("07:01:40"), self.flow_dt, 10,
                                            snapshot=True, snapshot_folder=str(dir_snapshot))
        def read_lines(file_name: str) -> list[str]:
            return (dir_snapshot / file_name).read_text().splitlines()
        output_files = ["veh.csv", "user.csv", "path.csv", "flow.csv", "costs.csv"]
        first_half_lines = {file_name: read_lines(file_name) for file_name in output_files}

        # Reload the snapshot: the state variables must be restored.
        supervisor = load_snaphshot(str(dir_snapshot / "snapshot"))
        self.assertEqual(supervisor.flow_dt, self.flow_dt)
        self.assertEqual(supervisor.tcurrent, Time("07:01:40"))
        self.assertEqual(supervisor.affectation_step, 1)
        self.assertEqual(supervisor.flow_step, 10)

        # Resuming is possible only with consistent parameters.
        with self.assertRaises(SupervisorStateError):
            supervisor.run(Time("07:00:00"), Time("07:03:00"), self.flow_dt, 10)
        with self.assertRaises(SupervisorStateError):
            supervisor.run(Time("07:01:40"), Time("07:03:00"), Dt(seconds=20), 10)

        # Second half of the simulation.
        # FIXME So far, the output files are re-opened (i.e. truncated) when the snapshot is reloaded,
        # hence they contain only the results of the second half.
        # It would be better to append the results to the existing files.
        supervisor.run(Time("07:01:40"), Time("07:03:00"), self.flow_dt, 10)

        # First half + second half must give the same results as the full run.
        for file_name in output_files:
            with self.subTest(file_name=file_name):
                lines_full_run = (dir_full_run / file_name).read_text().splitlines()
                lines_resumed = first_half_lines[file_name] + read_lines(file_name)[1:]  # Skip the header
                if file_name == "costs.csv":
                    # Rebuilding the graph from the snapshot changes the iteration order of the links
                    # and of the cost entries, hence the comparison ignoring these orders.
                    self.assertCountEqual(_normalize_costs(lines_full_run), _normalize_costs(lines_resumed))
                else:
                    self.assertListEqual(lines_full_run, lines_resumed)


def _normalize_costs(lines: list[str]) -> list[tuple]:
    """Parse the lines of a costs CSV file, making cost dictionaries comparable regardless of their key order."""
    rows = [line.split(';') for line in lines]
    return [(*row[:-1], ast.literal_eval(row[-1]) if index > 0 else row[-1]) for index, row in enumerate(rows)]
