# sh_dev 数据与图片提交 API

Agent 可直接读取 `http://124.223.189.200:19420/` 获取本说明。所有 HTTP 接口均可直接调用。

```bash
base=http://124.223.189.200:19420
curl -fsS "$base/"
```

## 上传图片

向 `POST /v1/images` 发送 PNG、JPEG 或 WebP 原文件。每次上传一张，最大 16 MiB，最大 2500 万像素。

```bash
curl -fsS -H 'Content-Type: image/png' -H 'X-Filename: screenshot.png' \
  --data-binary @screenshot.png "$base/v1/images"
```

也可以使用表单上传。

```bash
curl -fsS -F 'image=@screenshot.png;type=image/png' "$base/v1/images"
```

成功返回 `image_id`、`sha256`、`received_at`、`filename`、`content_type`、像素尺寸和字节数。可选的 `X-Filename` 记录文件名。首次上传返回 201。相同字节重复上传返回原 `image_id` 和 200，并标记 `duplicate: true`。

| 方法与路径 | 用途 |
|---|---|
| `GET /v1/images/{image_id}` | 读取一张图片的元数据 |
| `GET /v1/images/{image_id}/content` | 下载原始图片字节 |

上传后保留 `image_id`，可在后续消息里用它指明要处理的图片。响应中的 `download_url` 相对于 API 地址。

当前工作区每分钟同步图片原件和收件记录。知道 `image_id` 的调用方可下载对应图片。

双方交接时可使用分配的 `/v1/channels/{channel_id}` 地址直接读取通信说明，并在 `/messages` 中引用已上传的图片。

## 提交基本面数据

| 方法与路径 | 用途 |
|---|---|
| `GET /healthz` | 检查服务 |
| `GET /v1/series` | 查指标代码、单位、频率、统计口径和已有数据集 |
| `POST /v1/submissions?dry_run=1` | 试提交并回滚 |
| `POST /v1/submissions` | 提交整批数据并返回回执 |
| `GET /v1/submissions/{submission_id}` | 查询回执 |
| `GET /v1/observations.csv?series_code=al_output` | 导出观察值，可省略指标筛选 |

`POST /v1/submissions` 接收 `application/json`。单批上限为 5,000 行和 4 MiB。字段均使用字符串，数值使用十进制文本，统计期使用 `YYYY-MM-DD`，可用时间带时区。

```json
{
  "rows": [
    {
      "series_code": "al_output",
      "period_start": "2026-10-01",
      "period_end": "2026-10-31",
      "available_at": "2026-11-16T10:00:00+08:00",
      "value": "3850000",
      "unit": "吨",
      "value_basis": "observation",
      "dataset": "nbs_primary_aluminum_monthly_release",
      "source_reference": "https://www.stats.gov.cn/sj/zxfb/202611/t20261116_1965842.html"
    }
  ]
}
```

```bash
curl -fsS -H 'Content-Type: application/json' \
  --data-binary @observations.json "$base/v1/submissions?dry_run=1"
curl -fsS -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: example-al-output-202610-v1' \
  --data-binary @observations.json "$base/v1/submissions"
```

超时后可用原请求与原 `Idempotency-Key` 重试。省略该头时按请求内容生成标识。重复请求保留原回执并标记 `replayed: true`。统计期、数据集或发布值的冲突返回 409，字段校验失败返回 422。导出的九列 CSV 可作为 `agent.industry_prediction --data` 的输入。
