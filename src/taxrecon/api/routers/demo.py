"""Synthetic demo endpoints: run, sample files and showcase metrics."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from taxrecon.demo.service import demo_sample, run_demo, showcase_metrics

router = APIRouter()


@router.get("/demo/run")
def demo_run() -> dict[str, Any]:
    return run_demo()


@router.get("/demo/files/{kind}")
def demo_file(kind: str) -> Response:
    sample = demo_sample(kind)
    if sample is None:
        raise HTTPException(status_code=404, detail="Unknown demo sample file")
    content, media_type, filename = sample
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/showcase/metrics")
def showcase() -> dict[str, Any]:
    return showcase_metrics()
