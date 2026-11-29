# Vendored: the final rule set (papertrail_final_rules, 29 Nov)

Copied unchanged: `analysis/` (free_screens.py, free_assessment.py, free_screens_ext.py, run_case.py),
`scripts/` (rules.py, rules_ext.py, docreader.py, doctext.py, field_aliases.json) and RULES.md (sections 1-8).
`run_case.py` is only ever run as a DRY RUN here: documents are requested by PaperTrail's own PBC client
(budget cap, idempotency keys, never twice, api_calls log), see ../service.py. Nothing in here accuses.
