"""``settings.json`` in the models folder: what is left there by models Ninaivu
no longer has is taken out at start-up, and nothing else is touched."""

import json

import pytest

from ninaivu.media import model_catalog as mc


@pytest.fixture()
def models(tmp_path, monkeypatch):
    root = tmp_path / ".ai-models"
    root.mkdir()
    monkeypatch.setattr(mc, "models_root", lambda: root)
    return root


def _settings(root, **values):
    (root / "settings.json").write_text(json.dumps(values))


def test_settings_of_models_no_longer_used_are_taken_out(models):
    _settings(models, segmentation_model=str(models / "rmbg-1.4" / "onnx" / "model.onnx"),
              image_model=str(models / "magicbrush"), language_model="qwen3:4b")
    assert sorted(mc.drop_retired_settings()) == ["image_model", "segmentation_model"]
    assert json.loads((models / "settings.json").read_text()) == {"language_model": "qwen3:4b"}
    assert mc.drop_retired_settings() == [], "once"


def test_a_checkpoint_put_there_by_hand_is_left_alone(models, tmp_path):
    """docs/local-ai-editing.md: a household may name its own."""
    for own in (tmp_path / "elsewhere" / "magicbrush", tmp_path / "my-own-editor"):
        own.mkdir(parents=True)
        _settings(models, image_model=str(own))
        assert mc.drop_retired_settings() == []
        assert json.loads((models / "settings.json").read_text())["image_model"] == str(own)


def test_no_file_or_a_damaged_one_is_not_fatal(models):
    assert mc.drop_retired_settings() == []
    (models / "settings.json").write_text("{ not json")
    assert mc.drop_retired_settings() == []
    assert (models / "settings.json").read_text() == "{ not json"


def test_a_failed_model_download_is_logged(tmp_path, monkeypatch, caplog):
    import logging
    import threading

    root = tmp_path / "models"
    monkeypatch.setattr(mc, "models_root", lambda: root)

    downloader = mc.Downloads()
    finished = threading.Event()

    def failing_opener(*_args, **_kwargs):
        raise OSError("HTTP 404 Not Found")

    with caplog.at_level(logging.WARNING):
        started = downloader.start("lama", opener=failing_opener,
                                   on_end=lambda _: finished.set())
        assert started is True
        assert finished.wait(5.0)

    state = downloader.state("lama")
    assert state["status"] == "failed"
    assert "404" in state["error"]
    assert any("could not download lama" in r.message for r in caplog.records)

