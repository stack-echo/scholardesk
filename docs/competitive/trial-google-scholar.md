# Google Scholar 补查试用记录

参考 [SerpApi 的 Google Scholar 接口](https://serpapi.com/google-scholar-api)和[响应状态说明](https://serpapi.com/api-status-and-error-codes)。服务商是 SerpApi。请求经统一接入层，只发送公开文献题名，取前 5 条并排除纯引用记录。

## 离线验证

- 解析文档首组示例时，先清理示例中多余的尾逗号。10 条记录中取前 5 条，排除 1 条缺少论文链接的记录，剩余 4 条均提取到作者和年份。首条从 `publication_info.summary` 提取到 Harper 和 1977。结构化作者列表可能不完整，因此优先使用署名顺序。
- 区分成功零命中和请求失败。有些零命中响应也包含 `error` 字段，需结合 `search_metadata.status` 和空结果标记判断。
- 用模拟 HTTPS 响应覆盖补查、跳过、来源标注、计费请求缓存、鉴权失败、限流和密钥隔离。测试不使用真实配额。
- 本次环境没有 SerpApi 密钥，尚未验证线上召回率、延迟或账号额度。

## 启用方式

将 `SERPAPI_API_KEY` 设在 worker 环境中并重启。注册表的 `google-scholar` 条目只允许 L0。未设密钥或停用条目时跳过该源。题名检索成功但原文未入库时，`cite/match` 仍会显示未核验。
