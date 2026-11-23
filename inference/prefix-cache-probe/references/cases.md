# 历史观测

以下记录只适用于当时的版本和部署，不作为判定依据；对照新环境时重新探测。

- 2026-11-12，DCU sglang PD（DeepSeek-V4-Flash，0.5.18 系镜像）：同一请求第 3 次才命中；H20 vLLM 第 2 次命中。
- 2026-11-13，同上环境：DCU sglang PD 的 prefill 不做请求中途的前缀复用，也不复用生成 token；非 PD 部署两者都会做；开 write_through 无改善。1P1D 和 3P1D 结论一致。H20 vLLM 会复用生成段的 KV。
- 2026-11，同上环境：sglang 与 vLLM 注入的 “Reasoning Effort” 文本不同，比较前要求 prompt_tokens 相等；某些网关会重排 tool 的 key，每个 tool 多出约 5 个 token；LiteLLM 的 `/v1/messages` 曾把 max 降为 high。
- 2026-11，cc52 SWE 对照（1P1D 逐题配对）：DCU 未缓存的 input 约为 H20 的 1.49 倍。
