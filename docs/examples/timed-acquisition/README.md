# 34-station timed acquisition replay

The examples use the route layout `rbe201-sketch-20261202-v2` from
`45a37950426d65cbc6772318e9818bc1d0c999dc` and run the project's route
scheduler and timed recorder. All records are labeled `SOFTWARE_FIXTURE`.
Coordinates come from the route sketch, scaled at 100 trace units per
fixture unit. The test sensor publishes 23 °C and 51% relative humidity.
The replay prepares `TimedAcquisition` directly to exercise the `room_moving`
export format; it does not start a formal room run or supply a measured calibration.

| Scenario | How it ends | Recorded | Successful | Unrecorded |
| --- | --- | ---: | ---: | ---: |
| `normal` | Route completes (`route_complete`) | 34 | 34 | 0 |
| `interrupted` | Operator stops the route (`operator_stop`) | 4 | 2 | 30 |
| `shutdown` | Recorder closes directly (`operator_closed`) | 1 | 0 | 33 |

The normal run records S01–S34 in order. The interrupted run records a timeout
at S02, successes at S03 and S07, then a cancellation at S08. The shutdown run
closes the recorder while S01 is pending: S01 is cancelled and S02–S34 are
unrecorded. No route end event was sent, so `scheduler_missed_station_ids` is
empty in that manifest; `missed_station_ids` lists the 33 unrecorded stations.

The [replay report](replay-report.json) gives paths **relative to the directory
containing the report**, run IDs, counts, omissions and SHA-256 digests of the
raw CSV bytes. The replay compares the CSV and manifest point by point, checks
that each success uses a distinct, fresh fixture publication and that cancelled
or timed-out points have no reading or source. A fresh acquisition manager
reopens the sealed CSV and manifest to check both exports byte for byte.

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

To regenerate just the two documentation PNGs from the committed examples, run
`python tools/render_timed_previews.py --browser "/path/to/chrome"` from the
repository root. This uses a local Chrome/Chromium installation; the shared
frame fits both the entire dotted route and all planned stations at equal X/Y
scale. These previews are separate from the MATLAB map exports.

To exercise the generated normal and interrupted runs in the same MATLAB
importer used by the tests, start MATLAB in the repository root and run:

```matlab
addpath("matlab");
run_timed_fixture_validation("software-fixture", "software-maps");
```

Alternatively, use `"docs/examples/timed-acquisition"` in place of
`"software-fixture"` to validate the committed examples. Use a new output
directory each time. Expect 34 accepted/0 excluded from `normal` and
2 accepted/2 excluded from `interrupted`; S02 and S08 stay timeout and
cancellation. Both scenarios produce two PNGs and the accepted/excluded tables.
`shutdown` is verified by Python and is not a plotting input. The formal
`room_moving` mode must reject these labeled fixtures.

The committed examples passed the [MATLAB R2026b Update 2 offline run for PR
#13](https://github.com/Aiden-723/RBE201TC-Cybertruck/actions/runs/47004474010/job/143905731601).
Neither software replay nor the preview images verify surveyed room coordinates,
vehicle position at publication, or physical sensor performance.
