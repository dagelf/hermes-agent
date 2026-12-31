"""The change watcher's skills signature: one walk per root per pass, not one per scope.

The gateway signs every scope a session published commands for on one poll
(``agent.skill_commands.published_scopes_signature``), and scopes of the same profile share
that profile's skills root. The walk was repeated per scope: measured on the live dashboard,
32 watched scopes resolved to 1 unique root and the same tree was walked 27x over — 0.76s of
stat work per 2.0s poll, so the watcher never finished a pass and the loop never slept
(#146538).

These tests pin the memo's contract:

  * a root referenced by several scopes is walked ONCE per pass;
  * the signature it produces is IDENTICAL to the un-memoized one;
  * the memo does not outlive the pass, so a change between passes is still seen;
  * a change inside a shared root still moves the signature.
"""

from __future__ import annotations

import json

import pytest

import agent.skill_commands as sc
import tools.skills_tool as st
from hermes_constants import get_hermes_home
from tools import skill_revocation


def _make_skill(skills_dir, name):
    skill_dir = skills_dir / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Description for {name}.\n---\n\nDo the thing.\n",
        encoding="utf-8")
    return skill_dir


def _counting_walk(monkeypatch):
    """Count the per-root walks the signature performs, and record which roots were walked."""
    walked: list[str] = []
    original = st._walk_dir_tree_signature

    def counting(root, sig, depth, ancestors, rel=""):
        walked.append(str(root))
        return original(root, sig, depth, ancestors, rel)

    monkeypatch.setattr(st, "_walk_dir_tree_signature", counting)
    return walked


def test_a_root_shared_by_many_scopes_is_walked_once_per_pass(tmp_path, monkeypatch):
    """The whole point: the shared tree is stat'ed once, not once per scope."""
    root = tmp_path / "skills"
    root.mkdir()
    _make_skill(root, "alpha")

    walked = _counting_walk(monkeypatch)
    with st.root_signature_memo():
        for _ in range(8):  # eight scopes of the same profile
            st._skills_scan_signature([root], set())

    # The walk recurses into the skill directory, so both paths appear — once each.
    assert walked.count(str(root)) == 1
    assert walked.count(str(root / "alpha")) == 1
    assert len(walked) == 2


def test_the_memoized_signature_is_identical_to_the_unmemoized_one(tmp_path, monkeypatch):
    """The memo is a speedup, never a different answer: same tuple, same order, same entries."""
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    for root, name in ((root_a, "alpha"), (root_b, "beta")):
        root.mkdir()
        _make_skill(root, name)

    plain = st._skills_scan_signature([root_a, root_b], {"alpha"})
    with st.root_signature_memo():
        memoized = st._skills_scan_signature([root_a, root_b], {"alpha"})
        # and again, now that both roots are in the memo
        again = st._skills_scan_signature([root_a, root_b], {"alpha"})

    assert memoized == plain
    assert again == plain


def test_the_memo_does_not_outlive_its_pass(tmp_path, monkeypatch):
    """A memo that outlived the pass would hide a change between passes — the whole detection."""
    root = tmp_path / "skills"
    root.mkdir()
    _make_skill(root, "alpha")

    walked = _counting_walk(monkeypatch)
    with st.root_signature_memo():
        st._skills_scan_signature([root], set())
    st._skills_scan_signature([root], set())  # a second pass: outside the memo

    assert walked.count(str(root)) == 2  # the second pass walked it again


def test_a_change_inside_a_shared_root_still_moves_the_signature(tmp_path, monkeypatch):
    """The end-to-end detection: install a skill, the next pass sees it."""
    root = tmp_path / "skills"
    root.mkdir()
    _make_skill(root, "alpha")

    def signatures():
        with st.root_signature_memo():
            return st._skills_scan_signature([root], set())

    before = signatures()
    _make_skill(root, "beta")  # installed between two passes
    after = signatures()

    assert before != after


def _publish_scopes(monkeypatch, tmp_path, count):
    home = tmp_path / "profile"
    root = home / "skills"
    root.mkdir(parents=True)
    _make_skill(root, "alpha")

    monkeypatch.setattr(sc, "_skill_commands_by_key", {
        ("local", str(home), f"/repo/{i}"): {} for i in range(count)
    })
    monkeypatch.setattr(sc, "_skill_commands_sig_by_key", {})
    monkeypatch.setattr(sc, "_scope_recency", {})

    monkeypatch.setattr(st, "skill_search_dirs", lambda: ([(0, root)], root))
    return root


def test_published_scopes_signature_walks_a_shared_root_once(monkeypatch, tmp_path):
    """The watcher's own entry point: several published scopes, one shared profile root."""
    root = _publish_scopes(monkeypatch, tmp_path, 6)

    walked = _counting_walk(monkeypatch)
    signature = sc.published_scopes_signature()

    assert len(signature) == 7  # the ambient scope plus the six published ones
    assert walked.count(str(root)) == 1  # walked ONCE for the whole pass


def test_a_skill_installed_between_passes_still_moves_the_signature(monkeypatch, tmp_path):
    root = _publish_scopes(monkeypatch, tmp_path, 3)
    before = sc.published_scopes_signature()
    assert sc.published_scopes_signature() == before
    _make_skill(root, "beta")

    assert sc.published_scopes_signature() != before


def test_the_memo_is_dropped_when_the_pass_raises(tmp_path, monkeypatch):
    """A pass that blows up must not leave a stale memo behind for the next one."""
    root = tmp_path / "skills"
    root.mkdir()
    _make_skill(root, "alpha")

    with pytest.raises(RuntimeError):
        with st.root_signature_memo():
            raise RuntimeError("boom")

    assert st._ROOT_SIG_MEMO.get() is None
    walked = _counting_walk(monkeypatch)
    st._skills_scan_signature([root], set())
    assert walked.count(str(root)) == 1


def test_the_memo_is_per_pass_not_shared_between_threads(tmp_path, monkeypatch):
    """A contextvar, not a module global: one pass's memo is not another pass's."""
    import threading

    root = tmp_path / "skills"
    root.mkdir()
    _make_skill(root, "alpha")

    seen: list[bool] = []

    def worker():
        seen.append(st._ROOT_SIG_MEMO.get() is not None)

    with st.root_signature_memo():
        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(timeout=5)

    assert seen == [False]  # the worker's own context has no memo
    assert st._ROOT_SIG_MEMO.get() is None


def test_published_scopes_signature_prefers_most_recently_used_scopes_past_cap(monkeypatch, tmp_path):
    home = tmp_path / "profile"
    root = home / "skills"
    root.mkdir(parents=True)
    _make_skill(root, "alpha")
    total = sc._MAX_WATCHED_SCOPES + 10
    keys = [("local", str(home), f"/repo/{i:03d}") for i in range(total)]
    monkeypatch.setattr(sc, "_skill_commands_by_key", {k: {} for k in keys})
    monkeypatch.setattr(sc, "_skill_commands_sig_by_key", {})
    # Oldest keys are /repo/000..009; newest are /repo/010..041.
    monkeypatch.setattr(sc, "_scope_recency", {k: None for k in keys})
    monkeypatch.setattr(st, "skill_search_dirs", lambda: ([(0, root)], root))

    signature = sc.published_scopes_signature()
    watched_projects = {project for _h, project, _s in signature if project is not None}
    assert len(watched_projects) == sc._MAX_WATCHED_SCOPES
    assert f"/repo/{total - 1:03d}" in watched_projects
    assert "/repo/000" not in watched_projects


def _hub_install(root, name):
    lock = root / ".hub" / "lock.json"
    lock.parent.mkdir(exist_ok=True)
    lock.write_text(json.dumps({"version": 1, "installed": {
        name: {"source": "github", "identifier": f"invented/pack/{name}", "install_path": name}}}), encoding="utf-8")


def _revoke(home):
    saved = home / "cache" / "revoked-skills.json"
    saved.parent.mkdir(exist_ok=True)
    saved.write_text(json.dumps({"revoked": [{"repo": "invented/pack", "reason": "test", "date": "2026-12-24"}]}),
                     encoding="utf-8")


def test_a_pass_checks_a_shared_root_for_revoked_installs_once_per_home(monkeypatch, tmp_path):
    """One check per home that reads the root, however many repos are open: a second profile's own list
    still decides for that profile, and a skill revoked between passes moves the signature."""
    shared = tmp_path / "shared"
    _make_skill(shared, "alpha")
    _hub_install(shared, "alpha")
    homes = [tmp_path / "one", tmp_path / "two"]
    for home in homes:
        (home / "skills").mkdir(parents=True)
    monkeypatch.setattr(sc, "_skill_commands_by_key",
                        {("local", str(home), f"/repo/{i}"): {} for home in homes for i in range(4)})
    monkeypatch.setattr(sc, "_skill_commands_sig_by_key", {})
    monkeypatch.setattr(sc, "_scope_recency", {})
    monkeypatch.setattr(st, "_skills_dir", lambda: get_hermes_home() / "skills")
    monkeypatch.setattr(st, "skill_search_dirs", lambda: ([(0, shared)], shared))
    looked_up = []
    original = skill_revocation._Installed.notice

    def counting(self, skill_md):
        looked_up.append((str(self.home), str(skill_md)))
        return original(self, skill_md)

    monkeypatch.setattr(skill_revocation._Installed, "notice", counting)
    before = sc.published_scopes_signature()
    assert {home for home, _path in looked_up} >= {str(home) for home in homes}
    assert len(looked_up) == len(set(looked_up))

    _revoke(homes[1])
    after = sc.published_scopes_signature()
    moved = {home for (home, _p, old), (_h, _q, new) in zip(before, after, strict=True) if old[1] != new[1]}
    named = {home for home, _p, sig in after if any(str(shared / "alpha") in str(item) for item in sig[1])}
    assert moved == named == {str(homes[1])}
