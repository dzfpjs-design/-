# 火情核查的可达性与核准航段接入

本功能扩展[飞行服务协议](INDUSTRY_AIRCRAFT_GATEWAY.md)。工作台只为启用核准航段的场站计算可达性。旧服务保留原有申请航线、机组审核和回执流程，不显示可达性结论。

## 登记与授权

在受保护的 `GA_AIRCRAFT_GATEWAYS_FILE` 中为对应服务增加 `corridor`。字段及可执行样本见 [network 和 feed](../tests/test_industry_flight_routes.py)。样本中的坐标、时长与覆盖半径均为测试输入。部署前由运营方提供核准数据。

- `approval` 为本次批准的航段集合编号，`valid_until` 为带时区的截止时间，`home` 为起降点名称。
- `stops` 中的航点以唯一 `name` 标识，`longitude`、`latitude` 与事件坐标同为 WGS84 经纬度。只有指定正数 `coverage_m` 的非起降点才参与现场覆盖判断。覆盖半径由场站核定，地形遮挡等因素须由场站先行评估。
- 每个 `legs` 项包含唯一 `code`、起点 `origin`、终点 `destination`、`distance_m` 和保守耗时 `seconds`。须把起降、爬升等耗时计入相应航段。每个编号对应控制端已核准的单向航迹，含高度和避障约束。禁止由端点间直线生成飞行指令。
- 变更前先核对在途任务的安全结束回执，停用服务，再更新登记文件并由管理员重新授权。更换航段会改变授权绑定。原登记失效时不可再凭新绑定补旧回执。

## 上报与领取

1. 场站沿用已有机器凭据领取任务，按 `/receive` 返回的 `authorization_revision` 绑定本次授权。通过 `POST /api/industry-aircraft/{service_id}/conditions` 上报授权版本、设备 `device_id`、`approval`、带时区的采集时间 `measured_at` 与下列实时值。采集时间严格递增，超过 45 秒需重新采集。轮询或重送相同报文不会续期。
2. `state` 取 `ready`、`grounded`、`low_battery`、`link_lost` 或 `airborne`。同时上报电量百分比 `battery_pct`、剩余续航 `remaining_seconds`、预留时间 `reserve_seconds`、观察时长 `observation_seconds`、气象和空域许可 `weather_clear`、`airspace_clear`，以及禁用航段编号列表 `blocked_legs`。这些值由机组或控制端提供。
3. 调度人签收并确认事件位置后，平台在可覆盖的航点中选择总耗时最短的有效往返路径，核对预留续航和批准期限。调度人分别确认规划和起飞。场站领取时会再次校验位置版本、航段、权限与时效。
4. `plan` 和 `start` 指令增加 `route`，其中包含核准编号、有序的去程 `outbound` 和返程 `inbound` 航段编号以及 `plan`。设备核对通过后，规划回执须原样带回 `route_digest` 与 `plan`。控制端仍须在实际执行前复核设备、航迹、许可和指令有效期，任何一项不符均禁止执行。

## 中断与恢复

- 排队时条件恶化会撤销待领取指令。条件恢复后只返回核对请求，不自动补发。已领取但不能起飞时，场站核实设备已安全停放后提交 `ended`、`grounded=true` 和对应凭证。
- 已起飞后失联不推定降落。现场人员可继续核查。恢复后上报起飞请求的 `request_id`，且机组明确 `return_authorized=true`、状态为 `airborne` 或 `low_battery` 时才开放返航请求。这里的许可必须覆盖当前环境和实际返航路径。
- 返航请求仍须人工确认。最终凭同一请求的安全落地回执结束，任务归档前仍需核对设备回执。
