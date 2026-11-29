# Vendored: the team's document rule engine

Copied unchanged from the team repository (UtkarshMidha/PaperTrail, commit ab381ac):
`scripts/rules.py` (RED/AMBER/GREEN findings, RULES.md), `scripts/actions.py` (change-log x access rights census),
`scripts/links.py` (employee <-> outside party links), `scripts/doctext.py` (document text), `RULES.md` (catalog).

Do not edit these files here: pull a newer copy with `papertrail.teamrules.service.VENDOR` and re-run.
They read a folder laid out as `<PT_DATA>/<dataset>/{pbc/*.json, docs_text/*.txt, records/, capex.json, cutoff.json}`;
`papertrail.teamrules.service.export_workspace` builds that folder from our document cache (0 units, 0 tokens).
Not vendored: `screens.py` / `followups.py` (they query the team's ClickHouse Cloud account; our DuckDB scheme sweep
in `papertrail.docs.service.scheme_sweep_plan` reproduces screens S1, S3, S4, S12 and S15).
