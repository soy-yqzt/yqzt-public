"""舆情侦探 Web 服务入口。"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import ai, ai_settings, config, grading, rules, services
from .db import init_db

BASE_DIR = config.BASE_DIR


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    rules.apply()
    services.merge_alias_duplicates()
    services.reconcile_red_flag_events()
    ai_settings.apply()
    services.init_default_data()
    # 队列重排首次启动可能要重建大量任务：放到后台线程执行，
    # 先让 /api/health 可用，避免平台因启动超时判定部署失败。
    app.state.reconsolidate_task = asyncio.create_task(
        asyncio.to_thread(services.consolidate_pending_agent_tasks)
    )
    services.start_hot_scheduler()
    try:
        yield
    finally:
        task = getattr(app.state, "reconsolidate_task", None)
        if task and not task.done():
            task.cancel()
        await services.stop_hot_scheduler()


app = FastAPI(title="舆情侦探", version="3.5.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")


def require_admin(x_admin_token: str | None = Header(default=None)) -> None:
    if config.ADMIN_TOKEN and x_admin_token != config.ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="管理员令牌无效")


class CollectRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    category: str = "celebrity"
    aliases: list[str] = Field(default_factory=list)
    market_scope: str = config.DEFAULT_MARKET_SCOPE
    max_events: int | None = None
    hot_title: str | None = Field(default=None, max_length=300)
    hot_url: str | None = Field(default=None, max_length=1000)
    hot_source: str | None = Field(default=None, max_length=100)

    @field_validator("market_scope")
    @classmethod
    def _check_market_scope(cls, value: str) -> str:
        value = (value or config.DEFAULT_MARKET_SCOPE).strip()
        if value == "overseas_only":
            return "global"
        if value not in config.MARKET_SCOPES:
            raise ValueError("market_scope 仅支持 domestic / global")
        return value


class AiSubmitRequest(BaseModel):
    output: str | dict[str, Any]


class AiBatchSubmitRequest(BaseModel):
    output: str | dict[str, Any]
    event_ids: list[int] = Field(default_factory=list)


class AiSettingsRequest(BaseModel):
    mode: str = Field(min_length=1, max_length=20)
    provider_name: str = Field(default="", max_length=80)
    base_url: str = Field(default="", max_length=500)
    model: str = Field(default="", max_length=120)
    api_key: str = Field(default="", max_length=500)
    clear_api_key: bool = False
    timeout: float | None = Field(default=None, ge=5, le=180)
    max_events: int | None = Field(default=None, ge=1, le=24)


class AiTestRequest(BaseModel):
    base_url: str = Field(default="", max_length=500)
    model: str = Field(default="", max_length=120)
    api_key: str = Field(default="", max_length=500)


class BasisIn(BaseModel):
    type: str = "media"
    title: str
    source: str = ""
    url: str = ""
    date: str = ""
    verified: bool = False


class OverrideRequest(BaseModel):
    level: str
    reason: str
    basis: BasisIn | None = None
    operator: str = "admin"


class BasisRequest(BaseModel):
    basis: BasisIn
    reason: str = "补充依据"
    operator: str = "admin"


class TaintedRequest(BaseModel):
    tainted: bool
    basis: str = ""
    reason: str = ""
    operator: str = "admin"


class ClearedRequest(BaseModel):
    evidence_type: str
    title: str
    source: str
    url: str = ""
    date: str = ""
    double_reviewed: bool = False
    operator: str = "admin"


class PlatformRequest(BaseModel):
    status: str
    note: str = ""
    evidence_url: str = ""
    operator: str = "admin"


class HotScanRequest(BaseModel):
    ai_recognize: bool = False
    source_keys: list[str] | None = None


class HotExtractRequest(BaseModel):
    title: str = Field(min_length=1, max_length=300)


class EntityLevelRequest(BaseModel):
    level: str
    reason: str = ""
    operator: str = "admin"


class BatchCollectRequest(BaseModel):
    names: list[str] = Field(min_length=1)
    category: str = "celebrity"


class HotSourceRequest(BaseModel):
    enabled: bool | None = None
    interval_minutes: int | None = Field(default=None, ge=5, le=1440)


class HotScanSettingsRequest(BaseModel):
    enabled: bool | None = None
    autoArchive: bool | None = None
    autoArchiveLimit: int | None = Field(default=None, ge=1, le=20)


class AdjudicateRequest(BaseModel):
    level: str
    reason: str
    basis: BasisIn | None = None
    operator: str = "admin"


class UnrelatedRequest(BaseModel):
    reason: str = ""
    operator: str = "admin"


class ReviewBatchRequest(BaseModel):
    action: str
    event_ids: list[int] = Field(min_length=1)
    reason: str = ""
    operator: str = "admin"


class RulesPayload(BaseModel):
    thresholds: dict[str, Any] = Field(default_factory=dict)
    floors: dict[str, Any] = Field(default_factory=dict)
    blockedSources: list[str] = Field(default_factory=list)
    blockedKeywords: list[str] = Field(default_factory=list)
    terms: dict[str, Any] = Field(default_factory=dict)
    tainted: dict[str, bool] = Field(default_factory=dict)
    tagRules: list[dict[str, Any]] = Field(default_factory=list)


class EntityProfileRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    category: str = Field(default="celebrity", max_length=30)
    aliases: list[str] = Field(default_factory=list)
    market_scope: str = Field(default=config.DEFAULT_MARKET_SCOPE, max_length=20)


class EventTagsRequest(BaseModel):
    tags: list[str] = Field(default_factory=list)


@app.get("/")
async def index():
    return FileResponse(str(config.STATIC_DIR / "index.html"))


@app.get("/admin")
async def admin_page():
    return FileResponse(str(config.STATIC_DIR / "admin.html"))


@app.get("/entity")
@app.get("/entity/{entity_id}")
async def entity_page(entity_id: int | None = None):
    """实体档案独立页面：前台点击实体卡片在新标签页打开，避免主页面卡顿。"""
    return FileResponse(str(config.STATIC_DIR / "entity.html"))


@app.get("/api/health")
async def health():
    return {
        "ok": True,
        "service": "舆情侦探",
        "version": "3.5.0",
        "ruleVersion": grading.RULE_VERSION,
        "ai": ai.status(),
        "sources": [
            {"key": key, "name": value["name"], "tier": value["tier"],
             "available": value["available"], "note": value["note"]}
            for key, value in config.SOURCES.items()
        ],
        "platforms": config.PLATFORMS,
    }


@app.get("/api/dashboard")
async def dashboard():
    return {
        "stats": services.dashboard_stats(),
        "ai": ai.status(),
        "ruleVersion": grading.RULE_VERSION,
        "sources": [
            {"key": key, "name": value["name"], "tier": value["tier"],
             "available": value["available"], "note": value["note"]}
            for key, value in config.SOURCES.items()
        ],
    }


@app.get("/api/entities")
async def entities(limit: int = Query(default=100, ge=1, le=500)):
    return {"items": services.list_entities(limit)}


@app.post("/api/entities/collect")
async def collect(body: CollectRequest, _: None = Depends(require_admin)):
    try:
        detail = await services.collect_entity(
            name=body.name,
            category=body.category,
            aliases=body.aliases,
            market_scope=body.market_scope,
            mode="collect",
            max_events=body.max_events,
            seed_doc=(
                {
                    "title": body.hot_title,
                    "url": body.hot_url or "",
                    "source": body.hot_source or "热搜",
                    "snippet": "",
                    "published_at": None,
                    "_seed": True,
                }
                if body.hot_title
                else None
            ),
        )
        return detail
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"收录失败：{exc}") from exc


@app.get("/api/entities/{entity_id}")
async def entity_detail(entity_id: int, visitor: bool = False):
    try:
        return services.get_entity_detail(entity_id, visitor=visitor)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/entities/{entity_id}/update")
async def update_entity(entity_id: int, _: None = Depends(require_admin)):
    entity = services.get_entity(entity_id)
    if not entity:
        raise HTTPException(status_code=404, detail="实体不存在")
    try:
        return await services.collect_entity(
            name=entity["name"],
            category=entity.get("category") or "celebrity",
            aliases=entity.get("aliases") or [],
            market_scope=entity.get("market_scope") or "domestic",
            mode="update",
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"更新失败：{exc}") from exc


@app.get("/api/entities/{entity_id}/level")
async def entity_level(entity_id: int, visitor: bool = False):
    try:
        detail = services.get_entity_detail(entity_id, visitor=visitor)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "entity_id": detail["id"],
        "level": detail["overall_level"],
        "levelScore": detail.get("overall_level_score"),
        "redFlag": detail.get("red_flag"),
        "tainted": bool(detail.get("tainted")),
        "taintedBasis": detail.get("tainted_basis") if not visitor else None,
        "cleared": bool(detail.get("cleared")),
        "evalStatus": detail.get("eval_status"),
        "evidenceAt": detail.get("evidence_at"),
        "recoveryEligibleAt": detail.get("recovery_eligible_at"),
        "levelBasis": [e.get("level_basis") for e in detail.get("events", [])],
        "ruleVersion": detail.get("ruleVersion"),
    }


@app.get("/api/entities/{entity_id}/level-history")
async def entity_level_history(entity_id: int):
    try:
        detail = services.get_entity_detail(entity_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"items": detail.get("logs") or []}


@app.get("/api/entities/{entity_id}/platforms")
async def entity_platforms(entity_id: int):
    try:
        detail = services.get_entity_detail(entity_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"items": detail.get("platforms") or []}


@app.post("/api/entities/{entity_id}/platforms/probe")
async def entity_platforms_probe(entity_id: int, _: None = Depends(require_admin)):
    entity = services.get_entity(entity_id)
    if not entity:
        raise HTTPException(status_code=404, detail="实体不存在")
    await services.probe_all_platform_status(
        entity_id, entity["name"], entity.get("aliases") or []
    )
    return {"items": services.get_entity_detail(entity_id).get("platforms") or []}


@app.post("/api/entities/{entity_id}/platforms/{platform}/probe")
async def entity_platform_probe(
    entity_id: int, platform: str, _: None = Depends(require_admin)
):
    entity = services.get_entity(entity_id)
    if not entity:
        raise HTTPException(status_code=404, detail="实体不存在")
    await services.probe_platform_status(
        entity_id, entity["name"], platform, entity.get("aliases") or []
    )
    return {"items": services.get_entity_detail(entity_id).get("platforms") or []}


@app.get("/api/hot/latest")
async def hot_latest(limit: int = Query(default=200, ge=1, le=500)):
    return services.latest_hot(limit)


@app.get("/api/hot/alerts")
async def hot_alerts(limit: int = Query(default=20, ge=1, le=100)):
    return {
        "items": services.list_hot_alerts(limit, visible_only=True),
        "stats": services.hot_alert_stats(visible_only=True),
    }


@app.post("/api/hot/scan")
async def hot_scan(body: HotScanRequest, _: None = Depends(require_admin)):
    try:
        return await services.scan_hot(
            ai_recognize=body.ai_recognize, source_keys=body.source_keys
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"热搜抓取失败：{exc}") from exc


@app.post("/api/hot/extract")
async def hot_extract(body: HotExtractRequest, _: None = Depends(require_admin)):
    return await services.extract_hot_entity(body.title)


@app.get("/api/ai/status")
async def ai_status():
    return ai.status()


@app.get("/api/ai/tasks")
async def ai_tasks(
    status: str = "pending_agent",
    limit: int = 50,
):
    return {"tasks": services.list_ai_tasks(status, max(1, min(limit, 200)))}


@app.get("/api/ai/tasks/all-prompt")
async def ai_tasks_all_prompt(_: None = Depends(require_admin)):
    """“处理全部任务”总指令：合并多个实体的待处理任务，一次回填。"""
    bundle = services.build_all_tasks_bundle()
    if not bundle.get("event_ids"):
        raise HTTPException(status_code=400, detail="当前没有待处理任务")
    return bundle


@app.get("/api/ai/tasks/{task_id}")
async def ai_task_detail(task_id: int):
    try:
        return services.get_ai_task(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/ai/tasks/submit-batch")
async def ai_tasks_submit_batch(body: AiBatchSubmitRequest, _: None = Depends(require_admin)):
    """一次性回填“处理全部任务”的 AI 结果（跨实体，以事件ID为键）。"""
    try:
        result = services.submit_ai_tasks_batch(
            body.output, body.event_ids or None
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/ai/tasks/{task_id}/submit")
async def ai_task_submit(
    task_id: int,
    body: AiSubmitRequest,
    _: None = Depends(require_admin),
):
    try:
        return services.submit_ai_task(task_id, body.output)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/ai/tasks/{task_id}/skip")
async def ai_task_skip(
    task_id: int,
    reason: str = "",
    _: None = Depends(require_admin),
):
    try:
        services.skip_ai_task(task_id, reason)
        return {"ok": True}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/admin/level-rules/current")
async def current_rules(_: None = Depends(require_admin)):
    return grading.rules_config()


@app.get("/api/admin/rules/config")
async def get_rules_config(_: None = Depends(require_admin)):
    return rules.public_config()


@app.put("/api/admin/rules/config")
async def update_rules_config(body: RulesPayload, _: None = Depends(require_admin)):
    try:
        return rules.save_config(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/admin/review-queue")
async def review_queue(_: None = Depends(require_admin)):
    return {"items": services.review_queue()}


@app.post("/api/admin/review/batch")
async def review_batch(body: ReviewBatchRequest, _: None = Depends(require_admin)):
    """待复核判定页批量操作：按原定级归档选中 / 删除选中。"""
    try:
        if body.action == "archive":
            return services.batch_review_archive(
                body.event_ids, reason=body.reason, operator=body.operator
            )
        if body.action == "delete":
            return services.batch_review_delete(body.event_ids, operator=body.operator)
        raise ValueError("action 必须是 archive 或 delete")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/admin/events/{event_id}/unrelated")
async def flag_unrelated(event_id: int, body: UnrelatedRequest, _: None = Depends(require_admin)):
    """前台人工校正：标记该舆情与实体无关，进入待复核队列。"""
    try:
        return services.flag_event_unrelated(event_id, reason=body.reason, operator=body.operator)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/admin/events/{event_id}/level/override")
async def override_level(event_id: int, body: OverrideRequest, _: None = Depends(require_admin)):
    try:
        basis = body.basis.model_dump() if body.basis else None
        return services.override_event_level(
            event_id, body.level, reason=body.reason, basis=basis, operator=body.operator
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/admin/events/{event_id}/adjudicate")
async def adjudicate_event(event_id: int, body: AdjudicateRequest, _: None = Depends(require_admin)):
    try:
        basis = body.basis.model_dump() if body.basis else None
        return services.adjudicate_event(
            event_id, body.level, reason=body.reason, basis=basis, operator=body.operator
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/admin/events/{event_id}/basis")
async def add_basis(event_id: int, body: BasisRequest, _: None = Depends(require_admin)):
    try:
        return services.add_event_basis(
            event_id, body.basis.model_dump(), reason=body.reason, operator=body.operator
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/admin/events/{event_id}/tainted")
async def set_tainted(event_id: int, body: TaintedRequest, _: None = Depends(require_admin)):
    try:
        return services.set_event_tainted(
            event_id, body.tainted, basis=body.basis, reason=body.reason, operator=body.operator
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/admin/events/{event_id}/cleared")
async def mark_cleared(event_id: int, body: ClearedRequest, _: None = Depends(require_admin)):
    try:
        return services.mark_event_cleared(
            event_id,
            evidence_type=body.evidence_type,
            title=body.title,
            source=body.source,
            url=body.url,
            date_value=body.date,
            double_reviewed=body.double_reviewed,
            operator=body.operator,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/admin/entities/{entity_id}/platforms/{platform}")
async def update_platform(
    entity_id: int, platform: str, body: PlatformRequest, _: None = Depends(require_admin)
):
    try:
        return services.update_platform_status(
            entity_id, platform, status=body.status, note=body.note,
            evidence_url=body.evidence_url, operator=body.operator,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/admin/entities")
async def admin_entities(
    limit: int = Query(default=500, ge=1, le=5000),
    _: None = Depends(require_admin),
):
    return {"items": services.admin_entities(limit), "total": services.count_entities()}


@app.post("/api/admin/entities/{entity_id}/profile")
async def update_entity_profile(
    entity_id: int, body: EntityProfileRequest, _: None = Depends(require_admin)
):
    try:
        return services.update_entity_profile(
            entity_id,
            name=body.name,
            category=body.category,
            aliases=body.aliases,
            market_scope=body.market_scope,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/admin/entities/batch-collect")
async def batch_collect(body: BatchCollectRequest, _: None = Depends(require_admin)):
    try:
        return await services.start_batch_collect(body.names, category=body.category)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/admin/batch-jobs")
async def batch_jobs(limit: int = Query(default=20, ge=1, le=100), _: None = Depends(require_admin)):
    return {"items": services.list_batch_jobs(limit)}


@app.get("/api/admin/batch-jobs/{job_id}")
async def batch_job_detail(job_id: int, _: None = Depends(require_admin)):
    try:
        return services.get_batch_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/admin/entities/{entity_id}/level/override")
async def override_entity_level(
    entity_id: int, body: EntityLevelRequest, _: None = Depends(require_admin)
):
    try:
        return services.override_entity_level(
            entity_id, body.level, reason=body.reason, operator=body.operator
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.delete("/api/admin/entities/{entity_id}/level/override")
async def clear_entity_level_override(
    entity_id: int, operator: str = "admin", _: None = Depends(require_admin)
):
    try:
        return services.clear_entity_level_override(entity_id, operator=operator)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.delete("/api/admin/entities/{entity_id}")
async def delete_entity(
    entity_id: int, operator: str = "admin", _: None = Depends(require_admin)
):
    try:
        return services.delete_entity(entity_id, operator=operator)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.delete("/api/admin/events/{event_id}")
async def delete_event(
    event_id: int, operator: str = "admin", _: None = Depends(require_admin)
):
    try:
        return services.delete_event(event_id, operator=operator)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/admin/events/{event_id}")
async def admin_event_detail(event_id: int, _: None = Depends(require_admin)):
    try:
        return services.get_event_detail(event_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/admin/events/{event_id}/tags")
async def update_event_tags(
    event_id: int, body: EventTagsRequest, _: None = Depends(require_admin)
):
    try:
        return services.update_event_tags(event_id, body.tags)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/admin/ai/stats")
async def ai_stats(limit: int = Query(default=20, ge=1, le=100), _: None = Depends(require_admin)):
    return services.ai_stats(limit)


@app.get("/api/admin/ai/settings")
async def get_ai_settings(_: None = Depends(require_admin)):
    return ai_settings.public_settings()


@app.put("/api/admin/ai/settings")
async def update_ai_settings(body: AiSettingsRequest, _: None = Depends(require_admin)):
    try:
        result = ai_settings.save_settings(body.model_dump())
        # 队列模式下立即按新的单次上限/长度预算重组已有待处理任务。
        if config.AI_MODE == "trae_agent":
            result["reconsolidated"] = services.consolidate_pending_agent_tasks()
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/admin/ai/test")
async def test_ai_settings(body: AiTestRequest, _: None = Depends(require_admin)):
    return await ai_settings.test_connection(
        base_url=body.base_url or None,
        model=body.model or None,
        api_key=body.api_key or None,
    )


@app.get("/api/admin/hot/sources")
async def hot_sources(_: None = Depends(require_admin)):
    return {
        "items": services.hot_source_config(),
        "scheduler": services.hot_scheduler_status(),
        "scanSettings": services.hot_scan_settings(),
    }


@app.put("/api/admin/hot/scan-settings")
async def update_hot_scan_settings(
    body: HotScanSettingsRequest, _: None = Depends(require_admin)
):
    try:
        settings = services.save_hot_scan_settings(
            {
                "enabled": body.enabled,
                "autoArchive": body.autoArchive,
                "autoArchiveLimit": body.autoArchiveLimit,
            }
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "scanSettings": settings,
        "scheduler": services.hot_scheduler_status(),
    }


@app.post("/api/admin/hot/sources/{source_key}")
async def update_hot_source(
    source_key: str, body: HotSourceRequest, _: None = Depends(require_admin)
):
    try:
        items = services.set_hot_source_config(
            source_key,
            enabled=body.enabled,
            interval_minutes=body.interval_minutes,
        )
        return {"items": items, "scheduler": services.hot_scheduler_status()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/admin/hot/scans")
async def hot_scans(limit: int = Query(default=20, ge=1, le=100), _: None = Depends(require_admin)):
    return {"items": services.hot_scan_history(limit)}


@app.get("/api/admin/hot/alerts")
async def admin_hot_alerts(
    limit: int = Query(default=50, ge=1, le=100),
    status: str | None = None,
    _: None = Depends(require_admin),
):
    return {
        "items": services.list_hot_alerts(limit, status=status),
        "stats": services.hot_alert_stats(),
    }


@app.post("/api/admin/hot/alerts/{alert_id}/recollect")
async def recollect_hot_alert(alert_id: int, _: None = Depends(require_admin)):
    try:
        return services.queue_hot_alert_archive(alert_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.delete("/api/admin/hot/alerts/{alert_id}")
async def delete_hot_alert(
    alert_id: int,
    delete_archive: bool = False,
    operator: str = "admin",
    _: None = Depends(require_admin),
):
    try:
        return services.delete_hot_alert(
            alert_id, delete_archive=delete_archive, operator=operator
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/events/{event_id}/reanalyze")
async def reanalyze(event_id: int, _: None = Depends(require_admin)):
    try:
        return await services.reanalyze_event(event_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"重新分析失败：{exc}") from exc


@app.exception_handler(Exception)
async def unhandled_exception(_request, exc: Exception):
    return JSONResponse(status_code=500, content={"detail": f"服务内部错误：{exc}"})
