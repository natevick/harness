This is a {{OWN_RUN_MARKER}}: the scheduled retro session. Read `{{RUNBOOK}}` and follow it exactly. It is the versioned contract for this job. {{SITE_NOTES}}

The collector has already run. Its output directory is `{{OUTDIR}}`. Whether this run is the daily check or the weekly retro is `kind` in `{{OUTDIR}}/manifest.json`, set by the collector; you do not choose it.

Your final message is delivered verbatim as the alert: at most 150 prose words, per the runbook's output contract. On a weekly run never emit `NO_ALERT`. On a daily run, emit exactly `NO_ALERT` and nothing else when your `SYNTHESIS.md` says `Alert: no`; otherwise alert. A window that could not be read is a DID-NOT-RUN, never a quiet day, and a quiet day is a run that read its window and found nothing.
