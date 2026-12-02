# 首令分组实到办理约定

普通场的请求和场册见 README.md。两种场次共用原调度与播音台服务。调度与播音台各自持久保留自己的办理结果。标识符沿用原格式，停点对按 `[甲, 乙]` 排列，分组字段用 `甲` 或 `乙`，通道用有向的 `[起点, 终点]` 表示。

## 开场和首播

调度 `POST /runs` 可加布尔字段 `split_first`。缺省或 `false` 沿用普通场。`true` 要求预演起步时两组均未到各自集合点，且两组均有该首令的边。失格开场或原场次号改用另一模式返回 409。首播前和首令结清后的普通改线沿用原约定。

台端沿用 `GET /runs/{run_id}/next` 和 `POST /broadcasts`。分组首播沿用实播外层的 `request_id` 作为首播号。首播 `event` 的 `before` 和 `after` 都是出声当时的实际停点，`map_id` 是实播图，`passages` 按组列出两条原边。场次只首播一次。首令已播且分组通行未结时，领续令返回 202，停点照实显示且 `cue` 为空。此前保存的首令凭据也不能再首次实播。

## 台端办理

| 请求 | 输入 | 成功结果 |
| --- | --- | --- |
| `POST /passage-permits` | `run_id`、`request_id`、`first_broadcast_id`、`group` | 准行原执，含 `permit_id`、`run_id`、`first_broadcast_id`、`group`、`map_id`、`passage` |
| `POST /passage-arrivals` | `run_id`、`request_id`、`first_broadcast_id`、`group`、`permit_id`、`station` | 实到原执，含这六项 |
| `GET /runs/{run_id}/passage` | 场次号 | `run_id`、`policy`、`positions`、`groups`、`change_request_id`、`cue` |

`policy` 为 `on_broadcast` 或 `per_group`。同时准行的场次可直接查到两张原执，领准入口只取回已有原执。逐组领取的场次按各自的首播原执办理，每组最多发一张准行。`groups` 以组别为键，各项含 `status`、`passage`、`permit`、`arrival`，未有原执的字段为空。状态值为 `unplayed`、`unpermitted`、`permitted`、`arrived`、`cancelled`。`change_request_id` 是当前待办的计划封道号，无待办时为空。`cue` 为当前可用的原领令凭据，不能续领时为空。查询不发令、不准行、不报到。

已发准行可在调度断联时兑现。实到必须凭本场本组的准行并报原目的站，每组的首次有效实到只记一次。已办的同号同参在失答或重开后返回原执。待核或因首令未结受阻返回 202，已失格的首次办理、串用原执、报错目的站或同号改参返回 409。未知场次及未知办理原执返回 404，字段无效返回 400。

## 调度与场册

计划封道沿用调度 `POST /changes` 的 `run_id`、`request_id`、`map_id`。仅在首播后至首令结清前受理一次，候选图的 `closed_passages` 须明确包含至少一条首令原边。资格冲突返回 409。准行与封道待办以各自在台端实际成立的先后为准。待办期间，只禁止在受封边上新增准行，已发的准行和未受封边的办理仍可继续。

待核返回 202 并保留最后确认图版。已准行的组都实到且未准行的组都受封，方可从有据停点核定新图。核定成功后，尚未准行的受封旧腿取消，续令取新图。无共同尾路时提交返回 422，未领旧腿恢复资格，已成立的原执可复领。`GET /changes/{request_id}` 可核回台端已有的结局，尚无结局时可同参续办原提交。终态查询沿用原接口的响应约定。未办计划封道的场次，两组均实到后可按原图继续。

原收场入口在首令未结时返回 202。分组场的场册仍按实播顺序保留 `events`，另有 `first_passage`，其中 `first_broadcast_id` 指向首播，`groups` 保留两组的原边和准行、实到或取消结局。若本次计划封道启用新图，`activation` 保存该改线原号、启用图、启用停点及尾路；否则该项为空。取消须能查到所依据的计划封道。封好的场册按原号复领。

## 演练输入

晨图取 `examples/maps.json` 中的 `morning`。S、T 同听「青」，原边分别到 U、V。`passage_rehearsal.py` 的 `passage_maps()` 提供两个候选图，`ARRIVAL_STATIONS` 给出两组的模拟实到站。`passage-closure` 封 T→V，U、V 可共听「黄」，U、T 可共听「绿」。甲实到 U 后，若乙已准行但未实到，改线待核且无续令。乙持原准行实到 V 后才可按「黄」续播。若乙在逐组领取口径下尚未准行且封道先成立，乙留在 T，按「绿」续播。按所公布的口径办理对应情形。

让乙实到请求在台端已返回成功但呼叫方收不到回复时失答。使用原库重开，原号同参应复领同一实到原执。再以 `passage-no-tail` 办理一场没有共同尾路的封道，核对拒绝前已成立的原执及原图上的后续资格。在首令未结和两组到齐后分别调用收场，核对待核和正式场册。可用 `relay_write` 扣住一次送达或丢弃一次上游响应。

`.pointwise-runtime.json` 启动两端，主端口的 `GET /ready` 返回 `desk_port`，供现场请求使用。`python3 -B passage_rehearsal.py exercise` 演练这些样例图上的普通场，核对实际 HTTP 回执、重开和场册。
