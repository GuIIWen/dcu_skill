#!/usr/bin/env python3
"""Build a manifest v1 JSON (status=declared) from sglang-pd-deploy plan.json/params.json or dcu-serve-deploy deploy_record.json; stdlib only."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def declared_field(value, evidence_list, note=""):
    return {
        "requested": value,
        "observed": None,
        "status": "declared",
        "evidence": evidence_list,
        "note": note,
    }


def unknown_field(note):
    return {
        "requested": None,
        "observed": None,
        "status": "unknown",
        "evidence": [],
        "note": note,
    }


def _ev(path: Path, locator: str):
    return {"path": str(path), "locator": locator, "timestamp": None}


def _req_dict(obj, label: str) -> dict:
    if not isinstance(obj, dict):
        raise ValueError(f"{label} must be a JSON object")
    return obj


def _collect_role_arg(resolved: dict, key: str):
    """Collect arg values by role; preserve per-member attribution whenever members differ or partially omit key."""
    role_members: dict[str, list[tuple[str, dict]]] = {}
    for mname, m in sorted(resolved.items()):
        role = m.get("role", "unknown")
        args = m.get("args")
        if not isinstance(args, dict):
            raise ValueError(f"params.json resolved.{mname}.args must be an object")
        role_members.setdefault(role, []).append((mname, args))
    out = {}
    for role, members in sorted(role_members.items()):
        if not any(key in args for _, args in members):
            continue
        per_member = {mname: (args[key] if key in args else None) for mname, args in members}
        serialized = {json.dumps(v, sort_keys=True, ensure_ascii=False) for v in per_member.values()}
        if len(serialized) == 1:
            out[role] = next(iter(per_member.values()))
        else:
            out[role] = per_member
    return out


def _req_nonempty_str(val, label: str) -> str:
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return val


def _expected_members_from_plan(plan: dict) -> dict[str, dict]:
    expected = {}
    instances = plan.get("instances")
    if not isinstance(instances, list) or not instances:
        raise ValueError("plan.json instances must be a non-empty list")
    for idx, inst in enumerate(instances):
        if not isinstance(inst, dict):
            raise ValueError(f"plan.json instances[{idx}] must be an object")
        iname = inst.get("name")
        role = inst.get("role")
        members = inst.get("members")
        if not isinstance(iname, str) or not iname.strip():
            raise ValueError(f"plan.json instances[{idx}].name must be a non-empty string")
        if not isinstance(role, str) or not role.strip():
            raise ValueError(f"plan.json instances[{idx}].role must be a non-empty string")
        if not isinstance(members, list) or not members:
            raise ValueError(f"plan.json instances[{idx}].members must be a non-empty list")
        multi = len(members) > 1
        for midx, mem in enumerate(members):
            if not isinstance(mem, dict):
                raise ValueError(f"plan.json instances[{idx}].members[{midx}] must be an object")
            rank = mem.get("rank", midx)
            mname = f"{iname}_r{rank}" if multi else iname
            expected[mname] = {
                "role": role,
                "node": mem.get("node"),
                "target": mem.get("target"),
                "instance": iname,
                "rank": rank,
            }
    return expected


def _validate_params_matches_plan(plan: dict, params: dict, params_path: Path):
    if plan.get("params_sha256") is not None:
        exp_sha = _req_nonempty_str(plan.get("params_sha256"), "plan.json params_sha256")
        act_sha = sha256_file(params_path)
        if act_sha.lower() != exp_sha.lower():
            raise ValueError(
                f"params.json sha256 ({act_sha[:12]}) does not match plan.json params_sha256 ({exp_sha[:12]}); "
                "plan.json and params.json appear to come from different render rounds"
            )
    plan_rid = plan.get("render_id")
    params_rid = params.get("render_id")
    if plan_rid is not None or params_rid is not None:
        if plan_rid != params_rid:
            raise ValueError(
                f"params.json render_id={params_rid!r} does not match plan.json render_id={plan_rid!r}; "
                "refusing cross-round mix"
            )
    resolved = params.get("resolved")
    if not isinstance(resolved, dict) or not resolved:
        raise ValueError("params.json resolved must be a non-empty object")
    expected = _expected_members_from_plan(plan)
    actual_keys = set(resolved.keys())
    expected_keys = set(expected.keys())
    if actual_keys != expected_keys:
        raise ValueError(
            f"params.json does not match plan.json members: "
            f"plan={sorted(expected_keys)} vs params={sorted(actual_keys)}"
        )
    for mname, exp in expected.items():
        entry = resolved[mname]
        if not isinstance(entry, dict):
            raise ValueError(f"params.json resolved.{mname} must be an object")
        if entry.get("role") != exp["role"]:
            raise ValueError(
                f"params.json resolved.{mname}.role={entry.get('role')!r} != plan role {exp['role']!r}"
            )
        for attr in ("node", "target", "instance", "rank"):
            if entry.get(attr) is not None and exp[attr] is not None and entry.get(attr) != exp[attr]:
                raise ValueError(
                    f"params.json resolved.{mname}.{attr}={entry.get(attr)!r} != plan {attr} {exp[attr]!r}"
                )


def _find_literal_unknown(v, path: str) -> str | None:
    if isinstance(v, str):
        return path if v.strip().lower() == "unknown" else None
    if isinstance(v, list):
        for i, item in enumerate(v):
            hit = _find_literal_unknown(item, f"{path}[{i}]")
            if hit is not None:
                return hit
    elif isinstance(v, dict):
        for k, item in v.items():
            hit = _find_literal_unknown(item, f"{path}.{k}")
            if hit is not None:
                return hit
    return None


def build_manifest_from_deploy_record(
    record_path: Path,
    *,
    run_id: str | None = None,
    question: str = "",
    intended_variables=None,
    baseline_run_id: str | None = None,
    candidate_run_id: str | None = None,
    cache_mode: str = "unknown",
    workload_hash: str | None = None,
    metric_definition: dict | None = None,
    min_context_length: int | None = None,
    purpose: str | None = None,
) -> dict:
    rec = json.loads(record_path.read_text(encoding="utf-8-sig"))
    if not isinstance(rec, dict) or rec.get("record_type") != "dcu_serve_deploy":
        raise ValueError(f"invalid dcu-serve-deploy deploy_record.json: {record_path}")
    unk_hit = _find_literal_unknown(rec, "deploy_record")
    if unk_hit is not None:
        raise ValueError(f"{unk_hit}: do not put literal 'unknown' in deploy_record.json; use null instead")
    rec_run_id = _req_nonempty_str(rec.get("run_id"), "deploy_record.json run_id")
    endpoint = _req_nonempty_str(rec.get("endpoint_url"), "deploy_record.json endpoint_url")
    served = _req_nonempty_str(rec.get("served_model_name"), "deploy_record.json served_model_name")
    image_ref = _req_nonempty_str(rec.get("image_ref"), "deploy_record.json image_ref")

    rec_purpose = rec.get("purpose")
    if rec_purpose is not None and rec_purpose not in ("target", "smoke"):
        raise ValueError(f"deploy_record.json purpose must be 'target', 'smoke', or null, got: {rec_purpose!r}")
    eff_purpose = purpose or rec_purpose
    eff_min_ctx = min_context_length if min_context_length is not None else rec.get("min_context_length")
    if eff_min_ctx is not None and (type(eff_min_ctx) is not int or eff_min_ctx <= 0):
        raise ValueError(f"min_context_length must be a positive integer, got: {eff_min_ctx!r}")
    if eff_purpose == "target" and eff_min_ctx is None:
        raise ValueError("purpose='target' requires a positive integer min_context_length")
    tc_conc = rec.get("target_concurrency")
    if tc_conc is not None and (type(tc_conc) is not int or tc_conc <= 0):
        raise ValueError(f"deploy_record.json target_concurrency must be a positive integer or null, got: {tc_conc!r}")
    tc_scope = rec.get("target_concurrency_scope")
    if tc_scope is not None and tc_scope not in ("per_role", "per_instance"):
        raise ValueError("deploy_record.json target_concurrency_scope must be 'per_role', 'per_instance', or null")
    rec_ctx = rec.get("context_length")
    if rec_ctx is not None and (type(rec_ctx) is not int or rec_ctx <= 0):
        raise ValueError(f"deploy_record.json context_length must be a positive integer or null, got: {rec_ctx!r}")
    rec_page = rec.get("page_size")
    if rec_page is not None and (type(rec_page) is not int or rec_page <= 0):
        raise ValueError(f"deploy_record.json page_size must be a positive integer or null, got: {rec_page!r}")

    fields = {
        "model.served_name": declared_field(served, [_ev(record_path, "served_model_name")], "来自 dcu-serve-deploy 记录，需与运行日志核对"),
        "runtime.image_ref": declared_field(image_ref, [_ev(record_path, "image_ref")], "来自 dcu-serve-deploy 记录"),
        "cache.router": declared_field({"url": endpoint}, [_ev(record_path, "endpoint_url")], "服务对外访问入口"),
    }
    if rec.get("model_path"):
        fields["model.path"] = declared_field(rec["model_path"], [_ev(record_path, "model_path")])
    else:
        fields["model.path"] = unknown_field("deploy_record.json 未提供 model_path")
    if rec.get("engine"):
        fields["runtime.engine"] = declared_field(rec["engine"], [_ev(record_path, "engine")])
    if rec.get("image_digest"):
        fields["runtime.image_digest"] = declared_field(rec["image_digest"], [_ev(record_path, "image_digest")], "需与运行期 docker image inspect 实测记录核对后升级为 verified")
    if rec_ctx is not None:
        fields["runtime.context_length"] = declared_field(rec_ctx, [_ev(record_path, "context_length")], "需与启动日志实测 context_len 核对后升级为 verified")
    topo = {
        k: rec[k]
        for k in ("container_name", "container_id", "started_at", "cards", "ports", "pgid_file", "script_path", "log_path")
        if k in rec and rec[k] is not None
    }
    if topo:
        fields["runtime.topology"] = declared_field(topo, [_ev(record_path, "cards/ports/container")], "部署记录声明的容器、卡号与脚本路径")
    if rec_page is not None:
        fields["cache.engine_args"] = declared_field({"page-size": rec_page}, [_ev(record_path, "page_size")])

    artifacts = [{
        "role": "dcu_serve_deploy_record",
        "path": str(record_path),
        "sha256": sha256_file(record_path),
        "bytes": record_path.stat().st_size,
    }]
    missing_evidence = [
        "尚缺运行期实机证据（启动日志实测 context_len 与 KV Cache 容量、物理卡型号与驱动/DTK 版本）",
    ]
    if eff_purpose is None:
        missing_evidence.append("部署记录未声明用途分级（purpose=target/smoke）与最低场景门槛")
    if not question.strip():
        missing_evidence.append("未填写本次实验要回答的核心问题（question）")
    limitations = [
        "所有字段均提取自 dcu-serve-deploy 结构化记录（status=declared）；正式对照归因前须结合同时间窗运行日志与实机证据核验并升级为 verified。",
    ]
    if eff_purpose == "target" and eff_min_ctx is not None and rec_ctx is not None and rec_ctx < eff_min_ctx:
        limitations.append(
            f"声明 context_length ({rec_ctx}) 低于 target min_context_length ({eff_min_ctx})；若为降配冒烟请改标 purpose='smoke'，不得用于正式目标结论。"
        )
    return {
        "schema_version": 1,
        "run_id": run_id or rec_run_id,
        "mode": "planned",
        "question": question,
        "baseline_run_id": baseline_run_id,
        "candidate_run_id": candidate_run_id,
        "intended_variables": list(intended_variables or []),
        "intended_changes": [],
        "observed_changes": [],
        "workload_hash": workload_hash,
        "cache_mode": cache_mode,
        "metric_definition": metric_definition,
        "target_constraints": {
            "purpose": eff_purpose,
            "min_context_length": eff_min_ctx,
            "target_concurrency": tc_conc,
            "target_concurrency_scope": tc_scope,
            "allow_pd_mismatch": [],
        },
        "time_range": {"start": None, "end": None, "timezone": "Asia/Shanghai"},
        "fields": fields,
        "comparison_verdict": None,
        "missing_evidence": missing_evidence,
        "minimum_retest": [],
        "artifacts": artifacts,
        "limitations": limitations,
    }


def build_manifest(plan_path: Path, params_path: Path | None, *, run_id: str | None = None,
                   question: str = "", intended_variables=None,
                   baseline_run_id: str | None = None, candidate_run_id: str | None = None,
                   cache_mode: str = "unknown", workload_hash: str | None = None,
                   metric_definition: dict | None = None,
                   min_context_length: int | None = None, purpose: str | None = None) -> dict:
    plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    if isinstance(plan, dict) and plan.get("record_type") == "dcu_serve_deploy":
        if params_path is not None:
            raise ValueError("--params is only valid with sglang-pd-deploy plan.json, not dcu-serve-deploy deploy_record.json")
        return build_manifest_from_deploy_record(
            plan_path,
            run_id=run_id,
            question=question,
            intended_variables=intended_variables,
            baseline_run_id=baseline_run_id,
            candidate_run_id=candidate_run_id,
            cache_mode=cache_mode,
            workload_hash=workload_hash,
            metric_definition=metric_definition,
            min_context_length=min_context_length,
            purpose=purpose,
        )
    if not isinstance(plan, dict) or not isinstance(plan.get("prefix"), str) or not plan["prefix"].strip():
        raise ValueError(f"invalid sglang-pd-deploy plan.json or dcu-serve-deploy deploy_record.json: {plan_path}")
    _expected_members_from_plan(plan)
    router = _req_dict(plan.get("router"), "plan.json router")
    image = _req_dict(plan.get("image"), "plan.json image")
    mooncake = _req_dict(plan.get("mooncake"), "plan.json mooncake")
    _req_nonempty_str(router.get("url"), "plan.json router.url")
    _req_nonempty_str(image.get("ref"), "plan.json image.ref")
    _req_nonempty_str(plan.get("served_model_name"), "plan.json served_model_name")

    params = None
    if params_path is not None:
        params = json.loads(params_path.read_text(encoding="utf-8-sig"))
        if not isinstance(params, dict):
            raise ValueError(f"invalid sglang-pd-deploy params.json: {params_path}")
        if params.get("prefix") is not None and params["prefix"] != plan["prefix"]:
            raise ValueError(f"params.json prefix={params['prefix']!r} != plan.json prefix={plan['prefix']!r}")
        _validate_params_matches_plan(plan, params, params_path)
        if params.get("features") is not None and not isinstance(params["features"], dict):
            raise ValueError("params.json features must be an object")
        if params.get("feature_policy") is not None and not isinstance(params["feature_policy"], dict):
            raise ValueError("params.json feature_policy must be an object")
        if params.get("router") is not None and not isinstance(params["router"], dict):
            raise ValueError("params.json router must be an object")

    resolved = (params or {}).get("resolved") or {}
    features = (params or {}).get("features") or {}
    policy = (params or {}).get("feature_policy") or {}

    prefills = [i for i in plan["instances"] if i.get("role") == "prefill"]
    decodes = [i for i in plan["instances"] if i.get("role") == "decode"]
    topo_summary = {
        "prefill_instances": len(prefills),
        "decode_instances": len(decodes),
        "instances": [
            {
                "name": i.get("name"),
                "role": i.get("role"),
                "ranks": i.get("ranks"),
                "port": i.get("port"),
                "members": [
                    {"node": m.get("node"), "target": m.get("target"), "cards": m.get("cards")}
                    for m in (i.get("members") or [])
                ],
            }
            for i in plan["instances"]
        ],
    }

    fields = {
        "model.served_name": declared_field(
            plan["served_model_name"],
            [_ev(plan_path, "served_model_name")],
            "来自渲染计划，需与运行日志或 /v1/models 核对",
        ),
        "runtime.image_ref": declared_field(
            image["ref"],
            [_ev(plan_path, "image.ref")],
            "仅包含镜像标签/引用，不含实机 docker image inspect 的 digest",
        ),
        "runtime.topology": declared_field(
            topo_summary,
            [_ev(plan_path, "instances")],
            "计划拓扑展开结果，不含实机卡型号与驱动/DTK 版本",
        ),
        "cache.mooncake_store": declared_field(
            {
                "enabled": mooncake.get("enabled"),
                "hicache_enabled": mooncake.get("hicache_enabled"),
                "expected_total": mooncake.get("expected_total"),
                "ranks": mooncake.get("ranks"),
                "ports": mooncake.get("ports"),
            },
            [_ev(plan_path, "mooncake")],
            "部署计划声明的 Mooncake Store 与 HiCache 开关状态",
        ),
        "cache.router": declared_field(
            {
                "url": router.get("url"),
                "expected_workers": router.get("expected_workers"),
                "prefill_policy": ((params or {}).get("router") or {}).get("prefill_policy"),
            },
            [_ev(plan_path, "router")] + ([_ev(params_path, "router.prefill_policy")] if params_path else []),
            "部署计划声明的 router 入口与策略",
        ),
    }

    if params is not None and params_path is not None:
        model_paths = _collect_role_arg(resolved, "model-path")
        if model_paths:
            fields["model.path"] = declared_field(
                model_paths, [_ev(params_path, "resolved.*.args.model-path")],
                "容器内模型路径（权重修订/哈希需另行核对）",
            )
        else:
            fields["model.path"] = unknown_field("params.json 中未包含 model-path")
        parallel = {}
        for k in ("tp-size", "dp", "dp-size", "ep", "ep-size", "attn-cp-size",
                  "mem-fraction-static", "context-length", "max-running-requests",
                  "cuda-graph-max-bs", "cuda-graph-max-bs-decode", "kv-cache-dtype"):
            vals = _collect_role_arg(resolved, k)
            if vals:
                parallel[k] = vals
        if parallel:
            fields["runtime.parallelism"] = declared_field(
                parallel, [_ev(params_path, "resolved.*.args")],
                "来自 params.json.resolved 的并行、显存、上下文与并发参数",
            )
            if "context-length" in parallel:
                fields["runtime.context_length"] = declared_field(
                    parallel["context-length"], [_ev(params_path, "resolved.*.args.context-length")],
                    "来自 params.json.resolved 的声明上下文长度（需结合启动日志核验升级为 verified）",
                )
        else:
            fields["runtime.parallelism"] = unknown_field("params.json 中未提取到并行与容量参数")
        mtp_policy = policy.get("mtp") if isinstance(policy.get("mtp"), dict) else {}
        mtp_val = {
            "requested": features.get("mtp"),
            "effective": mtp_policy.get("enabled", features.get("mtp")),
            "speculative_algorithm": _collect_role_arg(resolved, "speculative-algorithm"),
            "speculative_num_draft_tokens": _collect_role_arg(resolved, "speculative-num-draft-tokens"),
        }
        fields["runtime.mtp"] = declared_field(
            mtp_val, [_ev(params_path, "features.mtp"), _ev(params_path, "feature_policy.mtp")],
            "来自部署开关与 resolved args，需以启动日志核验实际生效路径",
        )
        hicache_args = {}
        for k in ("page-size", "enable-hierarchical-cache", "hicache-ratio", "hicache-write-policy",
                  "hicache-storage-backend", "disaggregation-transfer-backend"):
            vals = _collect_role_arg(resolved, k)
            if vals:
                hicache_args[k] = vals
        if hicache_args:
            fields["cache.engine_args"] = declared_field(
                hicache_args, [_ev(params_path, "resolved.*.args")],
                "来自 params.json.resolved 的缓存与传输参数",
            )
        else:
            fields["cache.engine_args"] = unknown_field("params.json 中未提取到缓存与传输参数")
        overrides = _collect_role_arg(resolved, "json-model-override-args")
        if overrides:
            fields["request.model_overrides"] = declared_field(
                overrides, [_ev(params_path, "resolved.*.args.json-model-override-args")],
                "服务端默认模型覆盖参数（如 reasoning effort profile）",
            )
    else:
        fields["model.path"] = unknown_field("未提供 params.json，无法提取容器内模型路径与详细启动参数")
        fields["runtime.parallelism"] = unknown_field("未提供 params.json")

    artifacts = [{
        "role": "sglang_pd_plan",
        "path": str(plan_path),
        "sha256": sha256_file(plan_path),
        "bytes": plan_path.stat().st_size,
    }]
    if params_path is not None:
        artifacts.append({
            "role": "sglang_pd_params",
            "path": str(params_path),
            "sha256": sha256_file(params_path),
            "bytes": params_path.stat().st_size,
        })

    raw_scen = plan.get("scenario")
    if raw_scen is not None and not isinstance(raw_scen, dict):
        raise ValueError("plan.json scenario must be an object or null")
    plan_scenario = raw_scen or {}
    plan_purpose = plan_scenario.get("purpose")
    if plan_purpose is not None and plan_purpose not in ("target", "smoke", "undeclared"):
        raise ValueError(f"plan.json scenario.purpose must be 'target', 'smoke', 'undeclared', or null, got: {plan_purpose!r}")
    raw_purpose = purpose or plan_purpose
    eff_purpose = raw_purpose if raw_purpose in ("target", "smoke") else None
    eff_min_ctx = min_context_length if min_context_length is not None else plan_scenario.get("min_context_length")
    if eff_min_ctx is not None and (type(eff_min_ctx) is not int or eff_min_ctx <= 0):
        raise ValueError(f"min_context_length must be a positive integer, got: {eff_min_ctx!r}")
    if eff_purpose == "target" and eff_min_ctx is None:
        raise ValueError("purpose='target' requires a positive integer --min-context-length (or plan.scenario.min_context_length)")
    tc_conc = plan_scenario.get("target_concurrency")
    if tc_conc is not None and (type(tc_conc) is not int or tc_conc <= 0):
        raise ValueError(f"plan.json scenario.target_concurrency must be a positive integer or null, got: {tc_conc!r}")
    tc_scope = plan_scenario.get("target_concurrency_scope")
    if tc_scope is not None and tc_scope not in ("per_role", "per_instance"):
        raise ValueError("plan.json scenario.target_concurrency_scope must be 'per_role', 'per_instance', or null")
    raw_mismatch = plan_scenario.get("allow_pd_mismatch")
    if raw_mismatch is not None and (
        not isinstance(raw_mismatch, list)
        or not all(isinstance(x, str) and x in ("context-length", "kv-cache-dtype") for x in raw_mismatch)
    ):
        raise ValueError("plan.json scenario.allow_pd_mismatch must be a list of allowed fields ('context-length', 'kv-cache-dtype') or null")

    target_constraints = {
        "purpose": eff_purpose,
        "min_context_length": eff_min_ctx,
        "target_concurrency": tc_conc,
        "target_concurrency_scope": tc_scope,
        "allow_pd_mismatch": list(raw_mismatch or []),
    }

    limitations = [
        "所有字段均提取自 sglang-pd-deploy 渲染产物（status=declared），未包含实机运行日志、镜像 Digest、物理卡型号与驱动/DTK 版本；正式对照归因前须结合运行期证据核验并升级为 verified。",
    ]
    if purpose is not None and purpose != plan_purpose:
        limitations.append(
            f"target_constraints.purpose 由 CLI 参数覆盖为 {purpose!r}（plan.json 原始声明为 {plan_purpose!r}）"
        )
    if min_context_length is not None and min_context_length != plan_scenario.get("min_context_length"):
        limitations.append(
            f"target_constraints.min_context_length 由 CLI 参数覆盖为 {min_context_length}（plan.json 原始声明为 {plan_scenario.get('min_context_length')!r}）"
        )

    missing_evidence = [
        "尚缺运行期实机证据（镜像 digest、物理卡型号与驱动/DTK 版本、启动日志实际生效 context_len 与 KV Cache 容量）",
    ]
    if eff_purpose is None:
        missing_evidence.append("部署计划未声明 [scenario] 用途分级（purpose=target/smoke）与最低场景门槛")
    if not question.strip():
        missing_evidence.append("未填写本次实验要回答的核心问题（question）")

    return {
        "schema_version": 1,
        "run_id": run_id or str(plan["prefix"]),
        "mode": "planned",
        "question": question,
        "baseline_run_id": baseline_run_id,
        "candidate_run_id": candidate_run_id,
        "intended_variables": list(intended_variables or []),
        "intended_changes": [],
        "observed_changes": [],
        "workload_hash": workload_hash,
        "cache_mode": cache_mode,
        "metric_definition": metric_definition,
        "target_constraints": target_constraints,
        "time_range": {"start": None, "end": None, "timezone": "Asia/Shanghai"},
        "fields": fields,
        "comparison_verdict": None,
        "missing_evidence": missing_evidence,
        "minimum_retest": [],
        "artifacts": artifacts,
        "limitations": limitations,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan", "--deploy-record", dest="plan", type=Path, required=True,
                    help="Path to sglang-pd-deploy plan.json or dcu-serve-deploy deploy_record.json")
    ap.add_argument("--params", type=Path, default=None,
                    help="Path to params.json (defaults to sibling params.json next to plan.json if present)")
    ap.add_argument("--no-auto-params", action="store_true",
                    help="Do not automatically load sibling params.json when --params is omitted")
    ap.add_argument("--run-id", default=None, help="Override manifest run_id (defaults to plan.prefix)")
    ap.add_argument("--question", default="", help="Comparison/experiment question")
    ap.add_argument("--baseline-run-id", default=None, help="Optional baseline run_id for comparison")
    ap.add_argument("--candidate-run-id", default=None, help="Optional candidate run_id for comparison")
    ap.add_argument("--cache-mode", choices=("cold", "warm", "mixed", "unknown"), default="unknown",
                    help="Declared cache mode (default: unknown)")
    ap.add_argument("--workload-hash", default=None, help="Optional workload dataset/prompt hash")
    ap.add_argument("--metric-definition", default=None,
                    help="Optional JSON object describing primary metric, window, and unit")
    ap.add_argument("--min-context-length", type=int, default=None,
                    help="Override target minimum effective context length")
    ap.add_argument("--purpose", choices=("target", "smoke"), default=None,
                    help="Override scenario purpose (target or smoke)")
    ap.add_argument("--intended-variable", action="append", default=[],
                    help="Planned variable field name (repeatable)")
    ap.add_argument("--out", type=Path, required=True, help="Output manifest v1 JSON path")
    args = ap.parse_args(argv)

    def _has_leaf(v):
        if v is None:
            return False
        if isinstance(v, str):
            return bool(v.strip())
        if isinstance(v, (int, float, bool)):
            return True
        if isinstance(v, list):
            return any(_has_leaf(x) for x in v)
        if isinstance(v, dict):
            return bool(v) and all(isinstance(k, str) and bool(k.strip()) for k in v) and any(_has_leaf(x) for x in v.values())
        return False

    metric_def = None
    if args.metric_definition:
        try:
            metric_def = json.loads(args.metric_definition)
            if not isinstance(metric_def, dict) or not _has_leaf(metric_def):
                raise ValueError("--metric-definition must be a non-empty JSON object with effective non-empty values")
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    params_path = args.params
    if params_path is None and not args.no_auto_params:
        try:
            peek = json.loads(args.plan.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            peek = None
        if not (isinstance(peek, dict) and peek.get("record_type") == "dcu_serve_deploy"):
            sibling = args.plan.parent / "params.json"
            if sibling.is_file():
                params_path = sibling

    try:
        manifest = build_manifest(
            args.plan,
            params_path,
            run_id=args.run_id,
            question=args.question,
            intended_variables=args.intended_variable,
            baseline_run_id=args.baseline_run_id,
            candidate_run_id=args.candidate_run_id,
            cache_mode=args.cache_mode,
            workload_hash=args.workload_hash,
            metric_definition=metric_def,
            min_context_length=args.min_context_length,
            purpose=args.purpose,
        )
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"error: failed to write manifest output: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({
        "run_id": manifest["run_id"],
        "mode": manifest["mode"],
        "fields": len(manifest["fields"]),
        "artifacts": len(manifest["artifacts"]),
        "out": str(args.out.resolve()),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
