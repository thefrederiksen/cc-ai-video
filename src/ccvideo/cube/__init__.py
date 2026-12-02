"""The video cube: every heavy video job runs in ONE container image on rented pods (owner, 1-2 Dec 2026).

A session prepares a JOB FOLDER - job.json plus its source files - and hands it over with

    ccvideo cube submit <job folder>

That one command rents the pods, captures the pieces side by side, joins them, levels the sound once,
and runs the full quality gate (`ccvideo qa`, the click check included) INSIDE the cube. The finished
file comes home only when the gate passed. A failed gate brings home the gate's report and no film.

  job.py     what a job folder must hold, and how a film is cut into pieces
  inside.py  what runs inside the container (`ccvideo cube capture|join`)
  pods.py    renting, reaching and terminating pods, and the daily spending cap
  submit.py  the front door: one resumable command, run again until it says DONE
"""
