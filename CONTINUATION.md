# 下一拍续音

拍控和发声板各管自己的库，通过环回 JSON HTTP 办理。领妥后关闭拍控进程，发声板仍可首响和复领。一次排练使用同一对拍控与发声板，使用各自原库重开可继续。现有谱面格式和普通链路见 README.md。下表定义本次新增的业务接口。

> 落地说明：以下接口已在 `desk.http`（拍控）与 `play.board`（发声板）实现。拍控统一签发并公布 `guaranteed` 口径，发声板另内置 `board_order` 引擎用于对照。除下表外，板端提供内部核验接口 `GET /board_resolve_receipt?board_receipt_id=…`，按首执号反查所属单号，使拍控在本单未响时仍能识别串单（409），依据未明则保持 202。

## 拍控

| 接口 | 输入 | 回报 |
| --- | --- | --- |
| `POST /stage` | `session_id`、`touch_id` | 续音单对象，含 `ticket_id`、`session_id`、`beat`、指定的 `touch_id`、`policy`、原计划成员 `voices` |
| `POST /stage_release` | `ticket_id`、`request_id` | 待核为 202。确认后返回 `ticket_id`、`request_id`、`board_receipt_id`、`stop_side` 和正式 `release` |
| `GET /stage_status` | 查询参数 `ticket_id` | `ticket` 为原续音单，`status` 为 `issued`、`sounding_confirmed` 或 `settled`，`board_receipt` 和 `release_receipt` 分别为已取得的首执或 `null` |
| `POST /beat` | 原 `session_id`、`beat`。推进续音拍时另交 `board_receipt_id` | 原逐拍结果。续音拍的 `frame` 加 `board_receipt_id`，成员依实际首响。核回前续音拍及后拍返回 202 |

单号和首执号使用正整数。`request_id` 是调用方给的拍控放键编号，首次受理后绑定原单。同一场只签一张续音单。同场同触键重交签发请求返回原单。首次签发时指定键已在奏且应响过下一拍，该拍没有任何自然起止或待执行换谱。续音单签发后，该拍的新换谱请求返回 409。其余拍的换谱按原入口办理。

`policy` 统一为 `guaranteed` 或 `board_order`，实现并公布一种。`guaranteed` 下板端按原单成员首响，当拍之后兑现指定键的放键。`board_order` 下，若板端先受理指定键的放键，则首响去掉该键。若首响先成，指定键当拍仍响，随后才停。板端已领单且可达时，`board_order` 的放键请求返回前应让板端受理，即使正式停序仍待核。失答或不可达时可按同号续办。`stop_side` 对应 `before` 或 `after`。`release` 延用原放键回报字段，`sequence` 必须在实际续音帧顺序的对应一侧。同路其他原触键按本来通道及音分持续。

`issued` 表示拍控尚无板端首响依据。`sounding_confirmed` 表示可查到板端首响且拍控尚未凭执推进。查询不推进、不出声。续音待核期间同场普通 `/release` 首办返回 409，`/close` 不能签出报告。拍控依据所配发声板的对应首执核对场次、拍位、单号和实际成员。未取得对应依据时续音拍返回 202。匹配首执推进该拍后，已提出的放键须按实响结清。没有放键申请也可以结清，`settled` 后新放键沿普通入口，旧放键号仍可复领。续音拍的成功 `/beat` 可用原场、原拍及原首执号复领首次逐拍结果。已知串场、串单、已登记号改参或另办一单返回 409，未知场次及单号返回 404。拒办和待核不虚记实奏或实停。

关场后的固定报告沿 `/report` 领用。对应 `kind=frame` 的事件 `data` 内可查实际成员和 `board_receipt_id`。有续音放键时，`kind=release` 事件对应正式的触键与顺序，按事件顺序可辨前停、后停。

## 发声板

| 接口 | 输入 | 回报 |
| --- | --- | --- |
| `POST /board_load` | `ticket` 为原 `/stage` 返回对象 | `ticket_id` 和 `status: loaded` |
| `POST /board_play` | `ticket_id` | 实响首执，含 `board_receipt_id`、`ticket_id`、`session_id`、`beat` 和实际 `voices` |
| `GET /board_receipt` | 查询参数 `ticket_id` | 首响前返回 202，首响后返回同一实响首执。未知单号返回 404 |

单内及首执中的 `voices` 逐项含 `touch_id`、`channel`、`bend_cents`。同单同内容可重送装板，改内容返回 409。首次 `/board_play` 落下该拍的实际输出。首响后重送或查询只返回原执。空的实际成员仍产生一拍实响记录和首执。发声板接收指定触键的放键时，面向操作者的请求仍由拍控 `/stage_release` 办理。

演练从项目根目录用 Python 3.11 启动两端。交付后的板端入口为 `python3 -B -m play.board --db board.sqlite3 --port 8766`。拍控入口为 `python3 -B -m desk.http --db rehearsal.sqlite3 --port 8765 --board-url http://127.0.0.1:8766`。两个进程均绑定 `127.0.0.1`，启动后输出 `{"port":实际端口}`，端口传 0 时使用输出端口。普通拍控启动仍可省略 `--board-url`。`.pointwise-runtime.json` 以 `start` 和 `/ready` 启动、探活拍控，`verify` 执行原回归，`demo` 展示原请求链路。

演练以 `examples.board_probe` 的记录作为发声板实响端口。一次真实模拟出声以 `record_sound(db, ticket_id=…, session_id=…, beat=…, voices=…)` 记录，`read_sounds(db)` 读出实际提交的各次记录，含静音帧。通过 `discard_success_reply(板端端口)` 取得代理端口，将一次 `/board_play` 送到代理即可使调用方在板端成功办理后遇到断答。用正常板端端口查回原件。`python3 -B examples/board_probe.py` 可检查记录器与失答代理。

## 课堂样例

`POST /freeze` 的请求体可用这份谱。

```json
{
  "title": "同路续音",
  "notes": [
    {"note_id": "P", "start": 1, "end": 3, "bends": {"1": 20, "2": 20}},
    {"note_id": "Q", "start": 1, "end": 4, "bends": {"1": 20, "2": 20, "3": 20}}
  ]
}
```

递交原谱开场并推进第 1 拍，从起音回报取 P、Q 的原触键。用 P 签第 2 拍续音单并装板，停掉拍控。经代理在板端办理首响，调用方失答。重开板端后复领首执，实响记录恰有一条且包含 1 路 +20 的 P、Q。重开拍控，先为 P 申请放键并尝试推后拍，未交原执时二者仍待核。持第 2 拍原执核回，帧内为 P、Q，P 的停序晚于该帧。第 3 拍只有 1 路 +20 的 Q，第 4 拍自然到止后关场，报告的第 2 拍与放键引用同一次办理。重复查询和复领不增加实响、拍位或停序。

另开一场，在发声板已领单的情况下先申请 P 放键，再办理首响。`guaranteed` 仍响 P、Q，P 后停。`board_order` 只响 Q，P 前停。两个口径的实出通道表都是 `{"1":20}`。可把其中一场的实响执号交给另一场核回，结果为 409，另一场拍位和触键状态保留。
