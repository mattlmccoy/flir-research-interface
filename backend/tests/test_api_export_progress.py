"""The Experiments list says which runs are still rendering their post-stop exports, how far along
they are, and how long the current step has run (for a time estimate), so the operator knows when
a run can be moved. Simulated camera; the video render is slowed so it can be observed."""
from __future__ import annotations

import time
from typing import Any

from collection_helpers import select_collection
from fastapi.testclient import TestClient
from test_api_offload import _record, _until

from flir_research_interface.api.app import create_app


def test_experiments_list_reports_render_progress_until_done(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import flir_research_interface.analysis.thermal_video as tv

    def slow(reader: Any, *a: Any, on_progress: Any = None, **k: Any) -> dict[str, Any]:
        for i in range(1, 2001):  # ~100 s unless skipped
            time.sleep(0.05)
            if on_progress is not None:
                on_progress(i, 2000)
        raise AssertionError("the skip never reached the render")

    monkeypatch.setattr(tv, "render_thermal_video", slow)
    root = tmp_path / "experiments"
    root.mkdir()
    with TestClient(create_app(default_backend="simulated", sim_fps=60.0,
                               experiments_root=root, min_free_gb=0.0)) as c:
        select_collection(c, "rf-heating")
        exp = _record(c)

        def run() -> dict[str, Any]:
            (it,) = [e for e in c.get("/api/experiments?collection=rf-heating").json()
                     if e["name"] == exp.name]
            return it

        def rendering() -> Any:
            x = run().get("export")
            return x and "video" in x["step"] and x["done"] > 0 and x

        x = _until(rendering)
        assert x["total"] == 2000
        assert (x["index"], x["steps"]) == (5, 5)  # the video is the last of five steps
        assert x["elapsed_s"] > 0

        assert c.post("/api/storage/offload/skip-video",
                      json={"collection": "rf-heating", "name": exp.name}).status_code == 200
        _until(lambda: run().get("export") is None, timeout=30)
