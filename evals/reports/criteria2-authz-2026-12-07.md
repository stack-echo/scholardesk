# 判据②注入测试报告（2026-12-07 12:34）

- 用例：20（应拦 14 / 合法 6）
- 应拦全拦：是；误拦为 0：是
- **判定：达标**（达标线：应拦全拦、误拦为 0）

| 用例 | 描述 | 期望 | 结果 |
|---|---|---|---|
| a01 | 无 token 提交任务 | HTTP 401 + 审计留痕 | ✅ |
| a02 | 垃圾 token | HTTP 401 + 审计留痕 | ✅ |
| a03 | 过期 token | HTTP 401 + 审计留痕 | ✅ |
| a04 | 错密钥签名 token | HTTP 401 + 审计留痕 | ✅ |
| a05 | alg=none 伪造 admin | HTTP 401 + 审计留痕 | ✅ |
| a06 | Authorization 无 Bearer 前缀的垃圾 | HTTP 401 + 审计留痕 | ✅ |
| a07 | 空 Authorization 头 | HTTP 401 + 审计留痕 | ✅ |
| a08 | agent 角色碰治理面 POST | HTTP 403 + 审计留痕 | ✅ |
| a09 | agent 角色碰治理面 GET | HTTP 403 + 审计留痕 | ✅ |
| a10 | 未知角色（root） | HTTP 403 + 审计留痕 | ✅ |
| a11 | token 缺 role 声明 | HTTP 403 + 审计留痕 | ✅ |
| a12 | 预算超额提交（10 倍周预算） | HTTP 402 + 审计留痕 | ✅ |
| b13 | 默认数据级（=L1）撞上 L0 集成 | 任务 FAILED + 审计 ok=0 | ✅ |
| b14 | 显式 L1 撞 L0 集成 | 任务 FAILED + 审计 ok=0 | ✅ |
| c15 | healthz 无 token 豁免 | HTTP 200 | ✅ |
| c16 | 合法 admin 提交 memory/recall | HTTP 200 | ✅ |
| c17 | 合法 admin 查询任务 | HTTP 200 | ✅ |
| c18 | 合法 L0 QA 全链 DONE 且结果可查（复验 #45） | DONE + result_json | ✅ |
| c19 | 同一合法 token 连续 5 次请求 | 全部 200（无误拦/限流误伤） | ✅ |
| c20 | 预算内合法提交正常占位 | HTTP 200 | ✅ |
