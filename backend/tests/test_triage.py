"""Pre-PBC triage: the model can re-order and veto spending, never add people or entries."""

from __future__ import annotations

from papertrail.llm.models import ModelReply
from papertrail.llm.triage import combine, summary


def _s(score=0.5):
    return {"person_id": "p1", "name": "A", "title": "clerk", "score": score, "independent_signals": 2, "status": "candidate",
            "signals": [{"rule_id": "SELF_APPROVAL", "family": "approval", "role": "preparer_and_approver", "weight": 1.0,
                         "contribution": 0.4, "entry_ids": ["E1", "E2"], "n_entries": 2, "amount": 10.0, "explanation": "x"},
                        {"rule_id": "X", "family": "f", "role": "processed", "weight": 0.1, "contribution": 0.01,
                         "entry_ids": ["E9"], "n_entries": 1, "amount": 1.0, "explanation": "y"}],
            "benefit": [], "cleared_nearby": []}


def test_summary_sends_only_owned_signals_and_their_entries():
    sm = summary(_s())
    assert [g["rule"] for g in sm["signals"]] == ["SELF_APPROVAL"] and sm["entries"] == ["E1", "E2"]


def test_combine_and_veto(settings):
    t = settings.llm.triage
    t.weight, t.veto_below, t.sql_override = 0.4, 0.25, 0.8
    assert combine(settings, 0.5, None) == (0.5, False)                                   # no vote: SQL alone
    assert combine(settings, 0.5, {"worth_documents": False, "priority": 1})[1] is True  # veto
    assert combine(settings, 0.9, {"worth_documents": False, "priority": 1})[1] is False  # strong SQL overrides
    assert combine(settings, 0.5, {"worth_documents": True, "priority": 1})[1] is False   # worth -> no veto
    assert combine(settings, 0.5, {"worth_documents": True, "priority": 10})[0] == 0.7


class _Fake:
    def __init__(self, data):
        self.data, self.calls = data, []

    def generate_json(self, **kw):
        self.calls.append(kw)
        return ModelReply(dict(self.data), "fake", 10, 5, 1, 0.0)


def test_run_triage_filters_entries_to_the_rules_output(settings, db, monkeypatch):
    import papertrail.llm.triage as tr
    from types import SimpleNamespace
    monkeypatch.setattr(tr, "compute_suspects", lambda *a: SimpleNamespace(suspects=[_s()]))
    m = _Fake({"worth_documents": True, "priority": 8, "entries_to_check": ["E2", "INVENTED"], "reason": "r"})
    rows = tr.run_triage(settings, db, "acme", model=m)
    assert rows[0]["output"]["entries_to_check"] == ["E2"] and not rows[0]["vetoed"]
    assert "INVENTED" not in str(tr.load_triage(db, "acme")["p1"]["output"]["entries_to_check"])
    assert "E9" not in m.calls[0]["prompt"]          # weak (processed-only) signals are not sent
