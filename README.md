# 青禾合奏排练服务

编谱员录入谱页草稿并冻结校样。教师用冻结版开练、逐拍推进和换谱，学员用实际原触键号提前放键。练习播毕后，教师领取包含原触键、通道、逐拍弯音及冻结谱出处的固定复盘。

## 本机运行

使用 Python 3.11 标准库。以下命令在项目根目录运行。

```sh
# 发声板（独立库与进程）
python3 -B -m play.board --db board.sqlite3 --port 8766
# 拍控；配上板端地址后办理续音单，省略 --board-url 仍是只含普通链路的拍控
python3 -B -m desk.http --db rehearsal.sqlite3 --port 8765 --board-url http://127.0.0.1:8766
python3 -B check_project.py
python3 -B demo.py
python3 -B demo_continuation.py
```

两端均绑定 `127.0.0.1`，启动时输出 `{"port": 实际端口}`，`--port 0` 可分配空闲端口。拍控和发声板各管自己的库，续音单经环回 JSON HTTP 办理；领妥后关闭拍控，发声板仍可首响，使用各自原库重开可继续复领。

## HTTP 接口

写请求传 JSON 对象。读请求将指定编号作为查询参数传入。成功返回 HTTP 200 和 JSON 对象。编号、拍号和序号均为整数，弯音单位为音分。

### 拍控（desk）

| 方法与路径 | 输入字段 | 结果 |
| --- | --- | --- |
| `POST /freeze` | `title`、`notes` | `edition_id` 和 `proof`，校样保留逐音条目及发声拍范围 |
| `POST /open` | `edition_id` | `session_id`、`edition_id`、`first_beat` |
| `POST /change` | `session_id`、`edition_id`、`beat` | `change_id`、目标拍和 `pending` |
| `GET /status` | `change_id` | 原申请、状态和裁决信息。状态为 `pending`、`applied` 或 `rejected` |
| `POST /beat` | `session_id`、`beat`，续音拍另交可选 `board_receipt_id` | `frame`、实际 `attacks`、当拍自然 `stops`、本拍 `change` 或空值 |
| `POST /release` | `session_id`、`touch_id` | 已实际停止的原触键、拍位、顺序和停止原因 |
| `POST /stage` | `session_id`、`touch_id` | 续音单：`ticket_id`、`session_id`、`beat`、`touch_id`、`policy`、原计划成员 `voices` |
| `POST /stage_release` | `ticket_id`、`request_id` | 待核返回 202；确认后返回含 `board_receipt_id`、`stop_side` 与正式 `release` 的回执 |
| `GET /stage_status` | `ticket_id` | 原 `ticket`、`status`、`board_receipt`、`release_receipt` |
| `POST /close` | `session_id` | 固定 `report_id`，同场重复关场复领原号 |
| `GET /report` | `report_id` | 固定报告及按实奏顺序排列的明细 |

### 发声板（board）

| 方法与路径 | 输入字段 | 结果 |
| --- | --- | --- |
| `POST /board_load` | `ticket`（原 `/stage` 返回对象） | `ticket_id` 和 `status: loaded`；同单同内容可重送，改内容 409 |
| `POST /board_play` | `ticket_id` | 实响首执 `board_receipt_id`、`ticket_id`、`session_id`、`beat` 和实际 `voices`；重送只复领原执 |
| `POST /board_release` | `ticket_id`、`request_id` | `stop_side` 为 `before` 或 `after`；同单另一编号返回 409 |
| `GET /board_receipt` | `ticket_id` | 首响前 202，首响后返回同一首执；未知单号 404 |
| `GET /board_resolve_receipt` | `board_receipt_id` | 按首执号反查所属单号，供拍控识别串单 |

### 下一拍续音

每个场次最多一张续音单，同场同触键重交 `/stage` 返回原单，换触键或另开一单返回 409。签发要求指定触键此刻在奏且下一拍仍发声，且该拍没有起音、自然到止或待执行换谱；签发后该拍的新换谱请求返回 409。

服务**公布并统一签发 `guaranteed` 口径**（发声板同时实现 `guaranteed` 与 `board_order` 两台引擎，便于对照演练）。`guaranteed` 下板端按原单成员首响，指定键在实响帧之后才停。`board_order` 下板端按放键与首响的受理顺序裁决：先受理放键则首响去掉该键（即使空成员也产生一拍实响并留拍），先成首响则该键当拍仍响、随后才停；同路其余触键保持原通道与音分。

续音单待核期间，普通 `/release` 首办返回 409、`/close` 不能签出报告，续音拍及后拍在凭执推进前返回 202。拍控凭同时匹配场次、拍位、单号和实际成员的板端首执推进该拍；串场、串单、已登记号改参返回 409，依据未明（含板端不可达、本单未响且执号无他属）返回 202。同号同参失答或重开可续办或复领，不重复产生实响、拍位或停序。

固定复盘的 `kind=frame` 事件 `data` 内含实际成员与 `board_receipt_id`；有续音放键时 `kind=release` 事件按事件顺序可辨前停（`before`）与后停（`after`）。普通拍与既有复盘链路不受影响。

谱页条目示例见 `examples/initial.json`。每个条目由 `note_id`、`start`、`end` 和 `bends` 构成。条目号在本页内唯一。发声区间含起拍且不含止拍。`bends` 的键为各发声拍的十进制字符串，每拍须有整数音分。空谱页可以冻结。谱面顺序是确定通道分配的并列规则之一，通道号依次为 1、2。

`frame.channels` 按通道号列出实际弯音，`frame.voices` 逐一列出当前发声的原触键、谱号、通道和实出音分。空拍也返回音帧。换谱只在指定拍正式裁决。该拍自然到止与此前已提交的放键先计入实际占用。仍响的旧音保留真实通道和原版逐拍弯音。新谱只采用起拍在边界及以后的条目。有合法完整分配时从该拍采用新版，无解时继续原谱。显式放键记在最近已播的拍位，顺序排在该拍已提交输出之后。放键释放后续占用，先前音帧及正式裁决保持原样。同场同一未来拍可登记一个换谱申请。

错误体为 `{"error": {"code": "…", "message": "…"}}`。格式、字段或谱面无效返回 400。未知冻结谱、场次、申请和报告返回 404。初谱不可播、过拍申请、同拍重复申请、越拍、无效原触键、关场后写操作和未播毕关场返回 409。目标谱在实际拍界无解时，合法推进仍成功返回当拍原谱实奏及 `rejected` 裁决。关场要求无在奏声部、无待播起音及无待处理的换谱。报告保存原实际输出，复领可跨服务进程。
