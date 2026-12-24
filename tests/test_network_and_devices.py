"""Folders that are not on this disk: shares and mapped drives.

Two different failures were both reported as "the Archive tab will not take
my folder":

* a mapped network drive was hidden from the picker on purpose;
* a share that is present but refuses this account says "does not exist".
"""



from ninaivu.archive import safety


# ---------------------------------------------------------------------------
# A share that is there but will not let us in
# ---------------------------------------------------------------------------

def test_an_unreachable_share_is_not_reported_as_a_typo():
    """"Does not exist" sends somebody to check their spelling for an hour."""
    problem = safety._why_not_a_folder("\\\\NAS\\Photos", "Source")
    assert "network" in problem.lower()
    assert "credential" in problem.lower() or "sign-in" in problem.lower() \
        or "signed in" in problem.lower()


def test_a_plain_missing_folder_still_says_so():
    """The common case must not be buried under network advice."""
    problem = safety._why_not_a_folder("C:\\definitely-not-here", "Source")
    assert "does not exist" in problem
    assert "network" not in problem.lower()


def test_a_unc_path_is_recognised_as_a_network_location():
    assert safety._is_network("\\\\NAS\\Photos") is True
    assert safety._is_network("//NAS/Photos") is True
    assert safety._is_network("C:\\Master") is False


# ---------------------------------------------------------------------------
# Mapped network drives are offered again
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# The picker
# ---------------------------------------------------------------------------

def test_the_picker_still_browses_an_ordinary_folder(as_admin, tmp_path):
    (tmp_path / "somewhere").mkdir()
    response = as_admin.get(f"/api/library/browse?path={tmp_path}")
    assert response.status_code == 200
    assert any(d["name"] == "somewhere" for d in response.get_json()["dirs"])
