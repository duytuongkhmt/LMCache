# Cost-Aware Telemetry API Response Guide

## Endpoint
```bash
curl -s 'http://127.0.0.1:8080/telemetry/cost-aware/events?limit=100' | python -m json.tool
```

## Response Structure

Khi gọi endpoint trên, bạn sẽ nhận được một JSON object với cấu trúc sau:

```json
{
  "schemaVersion": 1,
  "mpRunId": "550e8400-e29b-41d4-a716-446655440000",
  "events": [
    {
      "schemaVersion": 1,
      "mpRunId": "550e8400-e29b-41d4-a716-446655440000",
      "sequence": 1,
      "timestamp": 1703331600.123456,
      "type": "cost_aware.decision",
      "payload": {
        "prefetchRequestId": 0,
        "lookupAttemptId": "0",
        "externalRequestId": "req-123",
        "startToken": 0,
        "endToken": 128,
        "lookupStartedNs": 1703331600000000000,
        "planReadyNs": 1703331600050000000,
        "probeStartedNs": 1703331600025000000,
        "decisionNs": 25000000,
        "action": "REUSE",
        "reason": "cost_effective",
        "marginMs": 10.5,
        "profileId": "default",
        "avoidedPrefillMs": 50,
        "incrementalRetrievalMs": 15,
        "foundTokens": 100,
        "selectedTokens": 80
      }
    },
    {
      "schemaVersion": 1,
      "mpRunId": "550e8400-e29b-41d4-a716-446655440000",
      "sequence": 2,
      "timestamp": 1703331600.234567,
      "type": "cost_aware.publication",
      "payload": {
        "prefetchRequestId": 0,
        "lookupAttemptId": "0",
        "publishedTokens": 80,
        "boundaryToken": 128,
        "l2Tokens": 50
      }
    },
    {
      "schemaVersion": 1,
      "mpRunId": "550e8400-e29b-41d4-a716-446655440000",
      "sequence": 3,
      "timestamp": 1703331600.345678,
      "type": "cost_aware.settled",
      "payload": {
        "prefetchRequestId": 0,
        "lookupAttemptId": "0",
        "outcome": "SUCCESS",
        "payloadLogicalBytes": 51200,
        "stagingStartedNs": 1703331600200000000,
        "l1ReadyNs": 1703331600350000000
      }
    },
    {
      "schemaVersion": 1,
      "mpRunId": "550e8400-e29b-41d4-a716-446655440000",
      "sequence": 4,
      "timestamp": 1703331600.456789,
      "type": "mp.retrieve.end",
      "payload": {
        "transferKey": "transfer-001",
        "startToken": 0,
        "endToken": 128,
        "kvRank": 0,
        "device": "cuda:0",
        "logicalBytes": 51200,
        "restoredTokens": 128,
        "submitNs": 1703331600200000000,
        "mpCompletionNs": 1703331600350000000,
        "lookupAttemptId": "0",
        "attribution": "AVAILABLE",
        "engineReady": "UNVERIFIED"
      }
    }
  ],
  "nextCursor": "550e8400-e29b-41d4-a716-446655440000:4",
  "gap": false,
  "droppedCount": 0
}
```

## Thành phần chính

### 1. **schemaVersion** (int)
- Phiên bản schema của API
- Hiện tại là: `1`

### 2. **mpRunId** (string UUID)
- Định danh duy nhất cho session MP hiện tại
- Dùng để phát hiện khi MP restart
- Format: UUID v4 (ví dụ: `550e8400-e29b-41d4-a716-446655440000`)

### 3. **events** (array)
Danh sách các event telemetry được ghi lại. Mỗi event có:

#### Metadata chung:
- **schemaVersion**: Phiên bản schema của event
- **mpRunId**: ID của run hiện tại
- **sequence**: Số thứ tự event (tăng dần)
- **timestamp**: Unix timestamp (seconds.microseconds)
- **type**: Loại event (xem chi tiết dưới)
- **payload**: Dữ liệu cụ thể của event

#### Các loại event (type):

**a) `cost_aware.decision`** - Quyết định reuse KV cache
```
Payload:
- prefetchRequestId: ID của prefetch request
- lookupAttemptId: ID của lookup attempt
- externalRequestId: ID từ engine/vLLM
- startToken, endToken: Range token cần xử lý
- lookupStartedNs: Timestamp bắt đầu lookup (nanoseconds)
- planReadyNs: Timestamp khi plan ready
- probeStartedNs: Timestamp bắt đầu probe
- decisionNs: Thời gian decision (nanoseconds)
- action: "REUSE", "SKIP", "FALLBACK", etc.
- reason: Lý do quyết định
- marginMs: Margin time (milliseconds)
- profileId: Profile config được dùng
- avoidedPrefillMs: Thời gian prefill được tránh
- incrementalRetrievalMs: Thời gian retrieval
- foundTokens: Số token tìm được trong cache
- selectedTokens: Số token được chọn để reuse
```

**b) `cost_aware.publication`** - Xuất bản các token đã reuse
```
Payload:
- prefetchRequestId: ID của prefetch request
- publishedTokens: Số token xuất bản
- boundaryToken: Token cuối cùng
- l2Tokens: Số token trong L2 cache
```

**c) `cost_aware.settled`** - Kết thúc quá trình reuse
```
Payload:
- prefetchRequestId: ID của prefetch request
- outcome: "SUCCESS", "FAILED", etc.
- payloadLogicalBytes: Dung lượng dữ liệu (bytes)
- stagingStartedNs: Timestamp bắt đầu staging
- l1ReadyNs: Timestamp khi L1 ready
```

**d) `mp.retrieve.end`** - Hoàn thành truyền dữ liệu từ L2 → GPU
```
Payload:
- transferKey: Định danh transfer operation
- startToken, endToken: Range token được transfer
- kvRank: Rank trong multi-GPU setup
- device: Thiết bị GPU (ví dụ: "cuda:0")
- logicalBytes: Dung lượng dữ liệu (bytes)
- restoredTokens: Số token được restore
- submitNs: Timestamp submit transfer
- mpCompletionNs: Timestamp hoàn thành
- lookupAttemptId: Liên kết đến lookup attempt
- attribution: "AVAILABLE", "UNVERIFIED" (độ tin cậy correlation)
- engineReady: Trạng thái engine sẵn sàng
```

### 4. **nextCursor** (string)
- Cursor để lấy batch tiếp theo
- Format: `{mpRunId}:{sequence}`
- Ví dụ: `550e8400-e29b-41d4-a716-446655440000:4`
- Dùng để: `GET /telemetry/cost-aware/events?cursor={nextCursor}&limit=100`

### 5. **gap** (boolean)
- `true` nếu có các event bị drop/mất
- Nguyên nhân:
  - Buffer telemetry đầy (capacity mặc định: 4096)
  - Cursor đã hết hạn
  - MP session khác (mpRunId khác)
  - Chưa có event nào được ghi

### 6. **droppedCount** (integer)
- Tổng số event bị drop từ lần đầu
- Tăng khi buffer telemetry vượt dung lượng
- Giúp phát hiện mất dữ liệu

---

## Các trường hợp sử dụng

### 1. **Lấy trang đầu**
```bash
curl -s 'http://127.0.0.1:8080/telemetry/cost-aware/events?limit=100' | python -m json.tool
```
- Không cần cursor
- Lấy từ 100 event gần nhất (hoặc tất cả nếu < 100)
- Response sẽ có `nextCursor` để lấy batch tiếp theo

### 2. **Pagination - Lấy trang tiếp theo**
```bash
curl -s 'http://127.0.0.1:8080/telemetry/cost-aware/events?cursor=550e8400-e29b-41d4-a716-446655440000:4&limit=100' | python -m json.tool
```
- Dùng `nextCursor` từ response trước
- `limit` tối đa 500 (mặc định 100)

### 3. **Polling realtime**
```bash
while true; do
  curl -s "http://127.0.0.1:8080/telemetry/cost-aware/events?cursor=${cursor}&limit=50" | python -m json.tool
  # Cập nhật cursor từ response
  cursor=$(curl -s ... | jq -r '.nextCursor')
  sleep 1
done
```

### 4. **Xử lý gap**
```python
import requests
import json

response = requests.get('http://127.0.0.1:8080/telemetry/cost-aware/events?limit=100').json()

if response['gap']:
    print(f"⚠️  Có gap! Dropped events: {response['droppedCount']}")
    print(f"   Nhưng vẫn có {len(response['events'])} events trong buffer")

# Tiếp tục với nextCursor
next_response = requests.get(
    'http://127.0.0.1:8080/telemetry/cost-aware/events',
    params={'cursor': response['nextCursor'], 'limit': 100}
).json()
```

---

## Lỗi có thể gặp

| Status | Nguyên nhân | Cách xử lý |
|--------|------------|-----------|
| **200 OK** | Thành công | Xử lý `events[]` bình thường |
| **400 Bad Request** | Cursor không hợp lệ | Reset cursor hoặc không gửi cursor |
| **503 Unavailable** | Cost-aware telemetry không khả dụng (không bật observability) | Kiểm tra cấu hình MP, bật observability |

---

## Dạng JSON khi empty

Khi không có event nào:
```json
{
  "schemaVersion": 1,
  "mpRunId": "550e8400-e29b-41d4-a716-446655440000",
  "events": [],
  "nextCursor": "550e8400-e29b-41d4-a716-446655440000:0",
  "gap": false,
  "droppedCount": 0
}
```

---

## Hiểu luồng Cost-Aware KV Reuse

```
Sequence 1: cost_aware.decision
  ↓ (Quyết định reuse KV)
  
Sequence 2: cost_aware.publication
  ↓ (Xuất bản các token)
  
Sequence 3: cost_aware.settled
  ↓ (Kết thúc phase decision)
  
Sequence 4: mp.retrieve.end
  ↓ (Hoàn thành transfer dữ liệu)
  
Trả về tokens cho LLM engine
```

Các event này theo **sequence** tăng dần, giúp bạn:
1. **Tracking** một prefetch request từ decision → completion
2. **Timing analysis** (lookup latency, transfer time, etc.)
3. **Debugging** khi reuse không hoạt động như kỳ vọng
4. **Monitoring** cost-aware optimization effectiveness

---

## Thông tin thêm

Mã nguồn API:
- **Endpoint**: `lmcache/v1/multiprocess/http_apis/cost_aware_telemetry_api.py`
- **Subscriber**: `lmcache/v1/mp_observability/subscribers/metrics/cost_aware.py`
- **Event types**: `lmcache/v1/mp_observability/event.py`
- **Test**: `tests/v1/multiprocess/http_apis/test_cost_aware_telemetry_api.py`

Specifications:
- **API Contract**: `specs/001-cost-aware-kv-reuse/contracts/metrics-api.md`
- **Design**: `docs/design/v1/mp_observability/METRICS.md`

