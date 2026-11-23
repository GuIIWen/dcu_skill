#!/usr/bin/env python3
"""Build a manifest v1 JSON (status=declared) from sglang-pd-deploy plan.json / params.json; stdlib only."""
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


def _collect_role_arg(resolved: dict, key: str):
    by_role = {}
    for m in resolved.values():
        role = m.get("role", "unknown")
        args = m.get("args") or {}
        if key in args:
            by_role.setdefault(role, set()).add(json.dumps(args[key], sort_keys=True, ensure_ascii=False))
    out = {}
    for role, vals in sorted(by_role.items()):
        parsed = [json.loads(v) for v in sorted(vals)]
        out[role] = parsed[0] if len(parsed) == 1 else parsed
    return out


def build_manifest(plan_path: Path, params_path: Path | None, *, run_id: str | None = None,
                   question: str = "", intended_variables=None) -> dict:
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if not isinstance(plan, dict) or not plan.get("prefix") or not isinstance(plan.get("instances"), list):
        raise ValueError(f"invalid sglang-pd-deploy plan.json: {plan_path}")
    router = plan.get("router") or {}
    image = plan.get("image") or {}
    mooncake = plan.get("mooncake") or {}
    if not router.get("url") or not image.get("ref") or not plan.get("served_model_name"):
        raise ValueError("plan.json missing required router.url, image.ref, or served_model_name")

    params = None
    if params_path is not None:
        params = json.loads(params_path.read_text(encoding="utf-8"))
        if not isinstance(params, dict) or not isinstance(params.get("resolved"), dict):
            raise ValueError(f"invalid sglang-pd-deploy params.json: {params_path}")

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
        fields["model.path"] = declared_field(
            model_paths, [_ev(params_path, "resolved.*.args.model-path")],
            "容器内模型路径（权重修订/哈希需另行核对）",
        )
        parallel = {}
        for k in ("tp-size", "dp", "dp-size", "ep", "ep-size", "attn-cp-size",
                  "mem-fraction-static", "context-length"):
            vals = _collect_role_arg(resolved, k)
            if vals:
                parallel[k] = vals
        fields["runtime.parallelism"] = declared_field(
            parallel, [_ev(params_path, "resolved.*.args")],
            "来自 params.json.resolved 的并行与显存参数",
        )
        mtp_val = {
            "requested": features.get("mtp"),
            "effective": (policy.get("mtp") or {}).get("enabled", features.get("mtp")),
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
        fields["cache.engine_args"] = declared_field(
            hicache_args, [_ev(params_path, "resolved.*.args")],
            "来自 params.json.resolved 的缓存与传输参数",
        )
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

    return {
        "schema_version": 1,
        "run_id": run_id or str(plan["prefix"]),
        "mode": "planned",
        "question": question,
        "intended_variables": list(intended_variables or []),
        "time_range": {"start": None, "end": None, "timezone": "Asia/Shanghai"},
        "fields": fields,
        "artifacts": artifacts,
        "limitations": [
            "所有字段均提取自 sglang-pd-deploy 渲染产物（status=declared），未包含实机运行日志、镜像 Digest、物理卡型号与驱动/DTK 版本；正式对照归因前须结合运行期证据核验并升级为 verified。",
        ],
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan", type=Path, required=True, help="Path to sglang-pd-deploy plan.json")
    ap.add_argument("--params", type=Path, default=None,
                    help="Path to params.json (defaults to sibling params.json next to plan.json if present)")
    ap.add_argument("--no-auto-params", action="store_true",
                    help="Do not automatically load sibling params.json when --params is omitted")
    ap.add_argument("--run-id", default=None, help="Override manifest run_id (defaults to plan.prefix)")
    ap.add_argument("--question", default="", help="Comparison/experiment question")
    ap.add_argument("--intended-variable", action="append", default=[],
                    help="Planned variable field name (repeatable)")
    ap.add_argument("--out", type=Path, required=True, help="Output manifest v1 JSON path")
    args = ap.parse_args(argv)

    params_path = args.params
    if params_path is None and not args.no_auto_params:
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
        )
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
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
