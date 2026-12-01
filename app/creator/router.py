from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse

from . import service

router = APIRouter()


def _run(fn, *args, **kwargs):
    try:
        return JSONResponse(fn(*args, **kwargs), headers={"Cache-Control": "no-store"})
    except service.ApiError as exc:
        raise HTTPException(status_code=exc.code, detail=str(exc)) from None
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Lỗi máy chủ: {exc}") from None


@router.get("/creator")
@router.get("/creator/")
@router.get("/creator/index.html")
def creator_index():
    return FileResponse(os.path.join(service.WEB_DIR, "index.html"), headers={"Cache-Control": "no-cache"})


@router.get("/creator/files/{root}/{file_path:path}")
def creator_file(root: str, file_path: str):
    roots = service.file_roots()
    if root not in roots:
        raise HTTPException(status_code=404, detail="Không tìm thấy thư mục.")
    base = os.path.realpath(roots[root])
    target = os.path.realpath(os.path.join(base, file_path))
    if not target.startswith(base + os.sep) or not os.path.isfile(target):
        raise HTTPException(status_code=404, detail="Không tìm thấy tệp.")
    return FileResponse(target, headers={"Cache-Control": "no-cache"})


@router.get("/api/creator/elements")
def get_elements():
    return _run(service.api_elements)


@router.get("/api/creator/config")
def get_config():
    return _run(service.api_config_get)


@router.put("/api/creator/config")
def put_config(body: dict[str, Any] = Body(...)):
    return _run(service.api_config_put, body)


@router.get("/api/creator/voices")
def get_voices(refresh: int = Query(0)):
    return _run(service.api_voices, refresh == 1)


@router.get("/api/creator/auto")
def get_auto():
    return _run(service.AUTO.status)


@router.post("/api/creator/auto/trigger")
def post_auto_trigger():
    return _run(service.AUTO.trigger)


@router.post("/api/creator/auto/toggle")
def post_auto_toggle(body: dict[str, Any] = Body(default={})):
    return _run(service.AUTO.set_enabled, bool(body.get("enabled", True)))


@router.get("/api/creator/jobs")
def get_jobs():
    return _run(lambda: dict(jobs=service.JOBS.list()))


@router.post("/api/creator/jobs")
def post_job(body: dict[str, Any] = Body(...)):
    def _add():
        args = service.build_args(body)
        title = f"{body['cmd']} {body.get('target', 'all')} [{body.get('lang', 'all')}]" + (
            " · không giọng" if body.get("no_voice") else ""
        )
        return dict(id=service.JOBS.add(title, args))
    return _run(_add)


@router.get("/api/creator/jobs/{jid}")
def get_job_log(jid: str, start: int = Query(0, alias="from")):
    return _run(service.JOBS.log, jid, start)


@router.post("/api/creator/jobs/{jid}/cancel")
def cancel_job(jid: str):
    def _cancel():
        service.JOBS.cancel(jid)
        return dict(ok=True)
    return _run(_cancel)


@router.get("/api/creator/element/{z}")
def get_element(z: int):
    return _run(lambda: service.read_json(service.get_path(z)))


@router.put("/api/creator/element/{z}")
def put_element(z: int, body: dict[str, Any] = Body(...)):
    return _run(service.save_element, z, body)


@router.post("/api/creator/element/new")
def post_new_element(body: dict[str, Any] = Body(...)):
    return _run(service.new_element, body)


@router.get("/api/creator/outputs/{z}")
def get_outputs(z: int):
    return _run(service.api_outputs, z)


@router.get("/api/creator/narration/{z}")
def get_narration(z: int):
    return _run(service.api_narration, z)


@router.get("/api/creator/script/{z}")
def get_script(z: int):
    return _run(service.api_script, z)


@router.post("/api/creator/check")
def post_check(body: dict[str, Any] = Body(default={})):
    def _check():
        rc, out, err = service.run_sync(["check", str(body.get("target", "all")), "--lang", "all"])
        return dict(ok=rc == 0, lines=(out + err).strip().split("\n"))
    return _run(_check)


@router.post("/api/creator/open_folder/{z}")
def post_open_folder(z: int):
    return _run(service.api_open_folder, z)


@router.post("/api/creator/voice_preview")
def post_voice_preview(body: dict[str, Any] = Body(...)):
    return _run(service.api_voice_preview, body)


@router.post("/api/creator/pick_folder")
def post_pick_folder():
    return _run(service.api_pick_folder)
