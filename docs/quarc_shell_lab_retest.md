# Lab retest: December source compatibility update

This procedure exercises the current QM/Observe rearrangement workflow through
the shell. Everything runs locally on the lab PC. Source baselines are QM
`cqt-dev` at `a4aa152` and lab `cqt-dev` at `f50126e`. The shell branch is
`eo-quarc_shell`. Use a terminal with Bash and the existing lab environments.

## 1. Update the three checkouts

If a switch/pull reports local changes or divergence, preserve the lab work and
resolve that checkout before proceeding. Do not reset or discard those files.

```bash
cd "$HOME/Desktop/customer-cqt-wilkowski"
git fetch origin
git switch cqt-dev
git pull --ff-only origin cqt-dev

cd "$HOME/Desktop/cqt-naa"
git fetch origin
git switch cqt-dev
git pull --ff-only origin cqt-dev

cd "$HOME/Desktop/CQT-NeutralAtoms-Qibolab/qibolab_platforms_naa"
git fetch origin
git switch eo-quarc_shell
git pull --ff-only origin eo-quarc_shell
```

## 2. Prepare the existing lab services

Keep the usual ARTIQ master/session running against this lab checkout. Activate
its environment and start it with the established lab startup procedure if it
is not already running; activating an environment alone does not start ARTIQ.
The shell does not start that service. Ensure no other experiment or camera
viewer is holding the camera, and prepare instruments as for the working QM run.

In the terminal used for the shell:

```bash
source "$HOME/Desktop/customer-cqt-wilkowski/observe-work/.venv/bin/activate"
cd "$HOME/Desktop/CQT-NeutralAtoms-Qibolab/qibolab_platforms_naa"
cat lab-settings.json
```

Reuse the existing settings. `python_executable` must name
`/home/opxinterfacepc/Desktop/customer-cqt-wilkowski/observe-work/.venv/bin/python`;
`qm_checkout` and `lab_checkout` must name the two checkouts above. Do not install
or upgrade packages just to perform this test. Keep the current geometry,
classifier bundle and device configuration. An unresolved recovery journal
requires operator recovery before another run; do not delete it to bypass checks.

## 3. Run rearrangement

This command operates real hardware:

```bash
python examples/run_rearrangement.py --settings lab-settings.json --mode rearrangement --shots 2
```

Expected source/configuration setup: a 21×21 grid, 21×10 target (210 sites), two
shots and two images per shot. Initialization and compilation may take minutes.
The current experiment skips sorting for a shot whose first image has fewer
than 210 classified atoms. It still takes both images. A successful report is
workflow/output validation, not proof that movement occurred or the target filled.
Inspect before/after images to assess physical behavior.

## 4. Test calibration separately

After rearrangement finishes and cleanup completes, calibration can be tested:

```bash
python examples/run_rearrangement.py --settings lab-settings.json --mode calibration --shots 100 --reject-calibration
```

This captures calibration data and trains a new classifier without selecting it
for future runs. It does not run rearrangement afterward. Only use
`--accept-calibration` instead if selection of the new bundle is intended.

## 5. Inspect and return the new run diagnostics

Each command prints its `run_id` and outcome. The portable files are inside
this platform checkout, under `lab_reports/<run_id>/execution.log` and
`lab_reports/<run_id>/report.json`. Full snapshots and scientific outputs stay
on the lab PC; paths are recorded in the report.

For the new test's actual run ID:

```bash
report_run_id=REPLACE_WITH_THE_NEW_RUN_ID
cat "lab_reports/$report_run_id/report.json"
tail -n 100 "lab_reports/$report_run_id/execution.log"
git add -- "lab_reports/$report_run_id/execution.log" "lab_reports/$report_run_id/report.json"
git commit -m "Record lab shell test $report_run_id"
git push origin eo-quarc_shell
```

If execution fails, preserve its report/log. If cleanup is `incomplete` or
`unknown`, stop before another run and reconcile the previous hardware jobs and
recovery journal using the runner guide. Never retry hardware automatically.
