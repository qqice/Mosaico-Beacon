# Orca 只读侦察摘要

文件路径:行号 | 问题类型 | 说明
--- | --- | ---
`tools/test_mosaico_provider_view.py:86` | 源码断言脆弱 | 用函数名与注释切片再匹配字面字符串，调整排版或重命名可能误报，也不能验证 LVGL 运行行为。
`tools/test_agy_quota.py:142` | HTTP 覆盖缺口 | v3 测试绕过处理器构造并替换响应方法，可校验路由和 JSON，但不覆盖真实 HTTP 连接与报文。
`tools/agy_quota.py:168` | 错误状态合并 | 快照缺失、格式错误和读取失败都返回空值，在 v3 上难以区分未采集与已配置的数据源损坏。
`tools/stopwatch_bridge.py:310` | 读取错误信息丢失 | app-server stdout 的 `OSError` 被忽略，调用方只能看到通用退出状态，难以区分 I/O 失败原因。
`tools/quota_service.py:193` | 跨模块私有调用 | 采集器直接调用 app-server 客户端的私有 `_request()`，协议变更或替换测试客户端会跨模块传播。
`main/host/network_quota.cpp:1540` | 状态机耦合 | 同一网络主循环协调联网、首刷、锁屏无线窗口、TWT 和 OTA 调度，局部修改需要复查多条状态路径。
`main/debug/serial_debug.cpp:1058` | 串口分发过长 | `handleLine()` 把多个诊断领域的权限前置、解析和处理放在同一长函数，新增命令易受前序分支影响。
