# 34-station timed acquisition replay

The examples use the route layout `rbe201-sketch-20261202-v2` from
`45a37950426d65cbc6772318e9818bc1d0c999dc` and run the project's route
scheduler and timed recorder. All records are labeled `SOFTWARE_FIXTURE`.
Coordinates come from the route sketch, scaled at 100 trace units per
fixture unit. The test sensor publishes 23 °C and 51% relative humidity.

| Scenario | Recorded | Successful | Unrecorded |
| --- | ---: | ---: | ---: |
| Normal | 34 | 34 | 0 |
| Interrupted | 4 | 2 | 30 |

The interrupted run records a timeout at S02, successes at S03 and S07,
and a cancellation at S08. The [replay report](replay-report.json) lists
the paths, run IDs and SHA-256 digests. Each CSV and its manifest can be
reopened through the acquisition history.

- [Station calibration template](station-calibration-template.json), with
  surveyed coordinates and position evidence left blank.
- [Temperature preview](temperature-software-fixture.png) and
  [humidity preview](humidity-software-fixture.png), rendered from the
  software replay on the schematic route.

From the repository root, regenerate the inputs with Python:

```bash
python tools/replay_timed_acquisition.py --output software-fixture
python tools/timed_station_calibration.py --template timed-calibration.json
```

To run the MATLAB checks against the committed examples, start MATLAB in
the repository root and run:

```matlab
addpath("matlab");
run_timed_fixture_validation("docs/examples/timed-acquisition", "software-maps");
```

The MATLAB source passed static checks. Runtime validation, surveyed room
coordinates and hardware verification remain pending.
