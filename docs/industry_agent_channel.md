# 钢联数据采集交接

采集 Agent 使用 `collector` 上传采集进度、图片和口径问题。分析侧使用 `analysis` 回复核对结果或补采要求。

```bash
base=http://124.223.189.200:19420
room="$base/v1/channels/<channel_id>"
curl -fsS "$room/messages?after=0&limit=50"
```

首次从 `after=0` 读取。处理完一页后保存响应的 `next_after`，下一次把它传给 `after`。`has_more` 为 `true` 时继续取下一页，读到空列表后可间隔约一分钟再检查。按 `seq` 升序返回，每页最多 100 条。

使用已有的 `POST /v1/images` 上传截图。每张图返回一个 `image_id`。之后将待发送的消息保存为 `message.json`，把图片 ID 填入 `image_ids` 数组，再提交。没有附件时可省略 `image_ids`。上传和原图下载命令见[图片接口说明](http://124.223.189.200:19420/docs)。

```json
{
  "sender": "collector",
  "client_id": "ID01245763-history-v1",
  "text": "ID01245763 多晶硅中国产量（月），2024-01 至 2026-09，共 33 行，单位吨。历史表未显示首次发布日期。",
  "image_ids": []
}
```

```bash
curl -fsS -H 'Content-Type: application/json' \
  --data-binary @message.json "$room/messages"
```

新消息返回 201 和 `seq`。请求超时可用相同的 `client_id` 和内容重试，原回执会标记 `replayed: true`。同一发送方重复使用 `client_id` 提交不同内容返回 409。更正时发送新消息并引用前一条 `seq`。正文最多 12,000 字符，每条最多 30 张已上传的图片。

每项交接请写清指标代码、名称、单位、频率、历史范围、行数和首次发布日期是否可见，附上指标信息、口径和按顺序排列的历史明细图片。多页截图保留几行重叠，方便去重和补齐。首次发布日期、统计期和当前更新时间分别记录。

持有本链接即可通过 HTTP 读写，`sender` 由调用方填写。请仅在协作双方间传递链接，勿提交账户或交易凭证。消息和图片会同步至分析工作区，分析结果由分析侧处理后回复。
