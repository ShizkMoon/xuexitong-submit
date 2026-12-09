# xxt：学习通统一客户端重构设计（v1）

- 日期：2026-12-07。状态：设计稿，未开工。
- 输入：本仓库与读侧 pip 包全量勘察（scout，产物 23KB）；GitHub 生态 15 个项目调研（researcher，星数与最近推送为当日 GitHub API 读取，协议结论来自仓库源码原文）。
- 新项目独立仓库，建议 C:\Repos\xxt。本仓库冻结为参照实现；tests/ 下已采集的 HTML 全部搬为 fixture。

## 0. 结论

- 语言选 Rust：tokio + reqwest + scraper + serde + ratatui + rusqlite。Go 为备选，取舍见第 4 节。
- 形态：单 workspace，6 crate + 2 bin。CLI 与 TUI 共用一个二进制 xxt（沿用现有命令习惯）；后台调度 daemon xxtd；SQLite 为唯一持久层。
- 刷课引擎三条铁律。完成与否只认服务端 isPassed；本地 checkpoint 只做「下次从哪继续」的加速；写请求与上报一律不重放。
- 验证码（9010/antispider）做成事件化人机协同：命中即账号级暂停，人工在 TUI/CLI 内解除后恢复，自动化不再卡死。
- 签到一切形态排除；交卷不做 HTTP 自动化（公开生态无端点）。

## 1. 现状（scout 勘察，2026-12-07）

现状是三套实现共用一个协议：

| 实现 | 体量 | 覆盖 | 状态 |
|---|---|---|---|
| xxsubmit（本仓库 xuexitong_submit/） | 22 个 .py，5713 行 | 写侧全量 + 读侧渲染层，24 个子命令 | 活跃 |
| xxt（pip 包 xuexitong-cli 2.0.0，xuexitong_mcp/） | 3674 行 | 读侧协议全部 17 子命令 + MCP server + tkinter 悬浮窗 | 源码仓库不在本机（github.com/DanMo661/xuexitong-cli），site-packages 黑盒、无测试 |
| cx.mjs（Node + ego-browser） | 879 行 | UE 编辑器简答题同页填答 | 旁路补丁 |

功能现状：

| 能力 | 现状 | 证据 |
|---|---|---|
| 作业提交（全题型/暂存/恢复） | 有 | xuexitong_submit/submit.py（684 行） |
| 附件上传 | 有 | upload.py:77-90 |
| 题库自动作答（OCS 协议） | 有 | answerer.py（688 行） |
| 音频下载与转写 | 有，faster-whisper 可选 | audio.py |
| 考试 | 半成品：列表可读；进考场与填答靠 CDP + 人工滑块，不自动交卷 | exam.py:203-249 |
| 课表/通知/资料下载/云盘 | 有，读侧 | xuexitong_mcp/client.py:611-628、1015-1055、749-800、1056-1086 |
| 章节任务点 | 只读 | client.py:963-1014 |
| 刷课（视频/文档任务点） | 无，明确不做 | README.md:461-463 |
| AI 实践 | 无，全仓库 grep 零命中 | — |
| 签到 | 代码在，未验证 | sign.py（新项目不做） |
| TUI | 无 | render.py 仅 47 行表格输出 |
| 异步 | 无，全同步，批量靠 sleep 节流 | session.py 的 STUMIDDLE_BATCH_PAUSE=3.0 |

痛点，每条带出处：

1. 同一份 work/list 解析存在三处：session.py:317-372、xuexitong_mcp/client.py:798-838、cx-lib.mjs。
2. HTML 全正则无 DOM：pages.py:143-239 手写 div 开闭配对模拟嵌套。
3. DoworkPage 字段缺失静默变空串，错误拖到提交才暴露：models.py:129-133。
4. 凭据散在三处：site-packages 的 config.json 与 session_cookies.json（client.py:401-419 会把登录态写进解释器安装目录，换 Python 版本即失效）、~/.xxsubmit/config.json（config.py:39）、answer_cache.json。
5. 全同步：批量扫课靠 sleep 硬等。
6. 9010 验证码只能人工（processVerifyPng.ac 与 html/processVerify.ac，client.py:729-747），任何自动化撞上即卡死。
7. 考试依赖真实浏览器：cdp.py 241 行手写 CDP over WebSocket。
8. 上传整文件读进内存：upload.py:78。
9. cli.py 1037 行 argparse 与业务混编，completion.py 231 行手工同步补全。
10. 协议层装在 site-packages 是黑盒且无测试（pyproject.toml:9 硬依赖）。

现仓库有三条纪律是对的，新设计原样继承：

1. 写请求不重放：POST 结果不确定时落 pending（submit.py:655-676）；3xx 跳登录页判定为确定没写进去（session.py:170-230）。
2. workEnc/openc/enc 按 (courseid, clazzid) 缓存 + 课程级 4s 限流，9010 触发面收敛到 stucoursemiddle 一个入口（session.py:61-109）。
3. 作业状态措辞收敛成枚举，判断次序先认「未交」再认「已交」，避免子串交叉命中（status.py:41-52）。

## 2. 生态（researcher 调研，2026-12-07 当日 API 数据）

| 项目 | 语言 | star | 最近推送 | 功能面 | 形态 | 弱点 |
|---|---|---|---|---|---|---|
| ocsjs/ocsjs | TypeScript | 5619 | 2026-12-06 | 刷课+自动答题，覆盖超星/智慧树/职教云/大学MOOC | monorepo，按平台拆 adapter，油猴双载体 | README 一句话；依赖浏览器注入；题库闭源服务 |
| Samueli924/chaoxing | Python | 3994 | 2026-12-01 | 任务点全自动（视频/音频/文档/阅读/作业/直播/章节测验）、多账号、题库、推送 | api/ 模块化（base/process/answer/live/cipher/字体） | 单进程串行无断点；无 TUI；请求头写死 |
| CodFrm/cxmooc-tools | TypeScript | 2763 | 2022-02-07 | 任务点、倍速、题库 | 浏览器扩展 | 已归档 |
| cxOrz/chaoxing-signin | TypeScript | 1834 | 2024-10-14 | 五种签到+监测+QQ推送 | 前端+服务端 | 已归档；仅签到 |
| aquamarine5/ChaoxingSignFaker | Kotlin | 1350 | 2026-12-07 | 安卓伪造签到全家桶（滑块/人脸/位置/动态码/代签） | Xposed/原生 App | 仅安卓签到 |
| Dainoar/SuperAutoStudy | Java | 871 | 2026-07-14 | 云端刷课、断点续学、防挂机 | SpringBoot+Dubbo+MQ+Redis 微服务 | 部署重四件中间件；考试开发中 |
| eric-gitta-moore/chaoxing-sign-app | TypeScript | 618 | 2026-09-11 | 跨端第三方客户端、批量签到 | Tauri/Electron 系 | 签到为主 |
| yuban10703/chaoxingsign | Python | 594 | 2020-04-29 | 自动签到 | 单文件脚本 | 六年未更新 |
| AneryCoft/course_helper | Dart | 585 | 2026-12-06 | 学习通+雨课堂管理、签到、随堂练习 | Flutter | 签到导向，无视频上报 |
| ColdThunder11/ChaoXingDownload | JavaScript | 487 | 2023-02-13 | 网页课件下载按钮注入 | 油猴单文件 | 作者称已被超星针对性检测，故混淆发布 |
| unraous/uxuescript | Rust+Tauri2+Vue3 | 484 | 2026-12-04 | 章节推进、跳过已完成、AI 答题、font-cxsecret 字形还原 | 桌面+油猴+core.js 三形态 | 不自动交作业与考试；仅 Windows 验证 |
| liuyunfz/chaoxing_tool | Python | 417 | 2024-06-22 | 任务点、刷次数、资源下载 | 模块化 | 两年未推送 |
| hyskr/chaoxing-go | Go | 0 | 2026-10-24 | 登录、任务卡扫描、视频/文档学习、测验读写、试卷导出 | cmd/internal/cli、internal/chaoxing、internal/paper 严格分层；零第三方 HTTP；六目标交叉编译 | 0 star 无社区验证；不交卷 |
| butlanys/chaoxing-go | Go | 0 | 2026-10-23 | 全自动任务点、多账号并发 | Go + Wails | 无文档无测试 |
| declanhe/FuckXuexitongPro | Rust+Tauri+Vue3 | 1 | 2026-12-05 | 登录（含扫码）、心跳、文档任务、测验、托盘后台 | crypto/cxfont/runner/engine 分模块 | 跨会话无进度断点；macOS 未签名 |

（TechXueXi 5713 star 是学习强国不是学习通，已剔除。Gitee 检索返回空，缺口记录。）

空白有四个，15 个项目无一覆盖：

1. TUI：chaoxing/超星/学习通关键词与 Rust/Go 语言过滤下没有任何 TUI 项目。
2. 独立 daemon：最接近的是托盘后台与 Docker 常驻，没有「daemon 进程 + 控制面 + 状态库」形态。
3. 任务点级 checkpoint：SuperAutoStudy 声称断点续学但无粒度说明；hyskr 以服务端 PlayTime 为准、本地零写入；其余全无。
4. 读写刷一体：刷课项目不做提交，提交项目不做刷课，没有单一统一实现。

本仓库已有、公开生态没有可引用实现的端点，这是现成的差异化基础：

| 端点 | 用途 | 证据 |
|---|---|---|
| kb.chaoxing.com/pc/curriculum/getMyLessons | 课表按周 | client.py:611-628 |
| notice.chaoxing.com/pc/notice/getNoticeList | 通知中心 | client.py:1015-1055 |
| mooc1.chaoxing.com/coursedata/downloadData | 资料下载（302 到 CDN，Referer pan-yz.chaoxing.com） | client.py:749-800 |
| mooc1-api.chaoxing.com/exam-ans/exam/test/examcode/examlist | 全校考试安排 | client.py:952-961 |
| pan-yz.cldisk.com/pcuserpan/index + /opt/listres | 个人云盘 | client.py:1056-1086 |

已验证的刷课协议，两个独立仓库源码互证，可直接开工：

- 视频/音频进度上报：GET mooc1.chaoxing.com/mooc-ans/multimedia/log/a/{cpi}/{dtoken}，参数 clazzId、playingTime、duration、clipTime=0_{duration}、objectId、otherInfo、courseId、jobid、userid、isdrag、view=pc、enc、dtype、rt、_t；响应带 isPassed。
- enc 计算（Samueli924/chaoxing api/base.py 原文，hyskr 同式）：

~~~
md5("[{clazzId}][{userid}][{jobid}][{objectId}][{playingTime*1000}][d_yHJ!$pdA~5][{duration*1000}][0_{duration}]")
~~~

- 媒体元数据：ananas/status/{objectid}?k={fid}&flag=normal，status==success 才继续，取 duration 与 dtoken。
- 任务卡：mooc-ans/knowledge/cards（num 从 0 试到 6 累加）。
- 文档任务点完成：ananas/job/document；阅读任务点：ananas/job/readv2。
- 章节测验：mooc-ans/api/work 拉题 + mooc-ans/work/addStudentWorkNew 提交（pyFlag 空=提交、1=只保存）。
- 起点恢复：服务端任务状态自带 PlayTime，重跑从服务端值继续（hyskr 语义）。

## 3. 产品定义

| 域 | 能力 |
|---|---|
| 读 | courses、progress、chapters、hw 列表/详情、课表 today/next/week/ics、notice、materials+download、pan、考试安排 |
| 写 | hw show/export/probe/answer/submit/upload/audio；暂存、dry-run、pending 恢复、全题型、题库 |
| 刷 | brush plan/start/pause/resume/status/watch；任务点覆盖视频、音频、文档、阅读、章节测验；直播任务点 backlog（端点 zhibo.chaoxing.com/saveTimePc 有源码证据，未验证） |
| 辅助 | exam list/show/export/assist（CDP 填答，滑块与交卷人工确认）；AI 实践进 M7，先协议发现 |
| 不做 | 签到一切形态；HTTP 交卷自动化；多租户与代刷服务化 |

## 4. 技术选型

| 维度 | Rust | Go |
|---|---|---|
| TUI | ratatui 23.5k star，0.30.2（2026-06-19），crossterm 后端 | bubbletea 46k star + lipgloss 12.2k；tview 14.2k |
| 脏数据解析 | serde default/alias/untagged；scraper（html5ever）类型化 DOM | encoding/json + x/net/html，可用，约束弱 |
| 异步 | tokio 1.54.1（2026-10-21） | goroutine 原生 |
| 状态机 | enum + 穷尽匹配，非法状态不可构造 | struct + switch，靠纪律 |
| 交叉编译 | 六目标可行；Windows 单文件走 crt-static（具体参数未验证） | 改 GOOS/GOARCH 即得（hyskr 现成六产物证据） |
| 协议迭代速度 | 编译分钟级 | 秒级 |
| 生态参考 | uxuescript 484 star（Tauri）、FuckXuexitongPro（cxfont.rs） | hyskr/chaoxing-go（分层最完整、零第三方 HTTP） |

推荐 Rust，理由有三。

1. 本项目的风险集中在解析正确性：HTML DOM、font-cxsecret 字形反混淆、同字段多形态 JSON（isPassed 有时 bool 有时 0/1）。serde + scraper 把「字段缺失静默空串」（models.py:129-133 这一整类错误）变成带 fixture diff 的解析错误，编译期就挡住回归。
2. 刷课引擎是长周期有状态系统。任务状态用 enum 建模、转移穷尽匹配，配合 fake clock 能把「暂停-恢复-重跑」全部路径用测试走一遍。
3. TUI 是既定交付物。ratatui 与 bubbletea 同量级，此维度不构成决定差；serde+scraper+ratatui 的组合优势成立。

Go 备选：若更看重协议改版的迭代速度（学习通改版频繁），Go + bubbletea + hyskr 的分层模板是合理路线，代价是解析层类型保障与状态机刚性。本设计的 crate 划分与依赖方向对两语言都成立，切换只发生在实现层。

依赖清单（版本为 crates.io 当日读取）：

| crate | 版本 | 用途 |
|---|---|---|
| tokio | 1.54.1 | 异步运行时 |
| reqwest | 0.13.5 | HTTP，rustls；cookie 手工管理 |
| scraper | — | html5ever DOM |
| serde / serde_json | 1.0.157 | 序列化 |
| ratatui + crossterm | 0.30.2 | TUI |
| rusqlite（bundled） | — | SQLite |
| aes + cbc + md-5 | — | 登录 AES-CBC、enc 计算 |
| ttf-parser | — | cxfont 字形哈希 |
| clap + clap_complete | 4 | CLI 与补全生成 |
| keyring（Windows DPAPI）或 age | — | 凭据加密 |
| tracing | — | 日志 |
| thiserror / anyhow | — | 错误 |
| insta | — | snapshot 测试 |
| chromiumoxide（可选 feature） | — | 考试 assist |

## 5. 总体架构

~~~mermaid
flowchart TB
  subgraph F["前端 bin"]
    CLI["xxt CLI（clap）"]
    TUI["xxt TUI（ratatui）"]
    D["xxtd 调度 daemon"]
  end
  APP["xxt-app 用例编排"]
  SESS["xxt-session 登录·cookie·多账号"]
  ENG["xxt-engine 刷课引擎"]
  PROTO["xxt-proto 端点注册表·DOM 解析·cxfont·AES"]
  CORE["xxt-core 领域模型·状态机·策略"]
  STORE[("xxt-store SQLite")]
  NET["Chaoxing HTTP"]
  CLI --> APP
  TUI --> APP
  D --> ENG
  APP --> SESS
  APP --> ENG
  APP --> PROTO
  APP --> STORE
  ENG --> PROTO
  ENG --> CORE
  ENG --> STORE
  SESS --> PROTO
  SESS --> STORE
  PROTO --> NET
  CORE -.类型供下层使用.-> PROTO
~~~

| 单元 | 职责 | 禁止事项 |
|---|---|---|
| xxt-core | 领域模型（课程/章节/任务点/作业/题型/作业状态）、job 状态机、pacing 策略 | 不做任何 IO |
| xxt-proto | 端点注册表、请求构造、HTML/JSON 解析、cxfont、AES 登录加密 | 不碰终端、不打印、不落盘 |
| xxt-session | 多账号 profile、cookie jar 持久化与加密、登录探测、续期 | 不依赖前端 |
| xxt-store | SQLite：job 队列、checkpoint、缓存、资料索引、pending | 唯一持久层 |
| xxt-engine | 任务点作业执行、worker 池、限速、事件发布、恢复 | 只经 trait 依赖 proto/store |
| xxt-app | 用例编排，CLI/TUI 共用 | — |
| bin xxt | clap CLI + ratatui TUI | — |
| bin xxtd | 时间窗调度 daemon，拉起 engine | — |

依赖方向：前端 → app → {session, engine, proto, store}；engine → {core, proto(trait), store(trait)}；proto → core（仅类型）；任何单元不得反向依赖；错误一律 thiserror 类型化向上冒泡，前端决定展示方式。

分层纪律照 hyskr/chaoxing-go 移植：协议包不读终端、不打印响应、任务令牌与提交表单留在包内字段。

## 6. 子系统设计

### 6.1 会话与多账号

- 登录照抄已互证协议：POST passport2.chaoxing.com/fanyalogin，AES-128-CBC，key=u2oh6Vu^HWe4_AES（本地实现与两个上游仓库一致），参数 fid=-1、refer、t=true 等照 client.py:470-500。
- cookie 手工 jar：精确控制写入/回传语义（9010 流程依赖），每次响应后整包加密落 sessions 表。明文 cookie 不落盘。
- profile 目录：dirs 的 config 路径下 xxt/profiles/{id}/；Windows 用 DPAPI（keyring），跨平台兜底 age。
- 登录态探测 i.chaoxing.com/base，命中 passport2/login 或「用户登录」即整账号重登一次，保留现有语义。
- 扫码登录 v2 backlog（生态有实现证据：FuckXuexitongPro）。
- xxt migrate 非破坏导入三处旧凭据：site-packages 的 config.json 与 session_cookies.json、~/.xxsubmit/config.json、answer_cache.json。导入后原文件不动。

### 6.2 协议层

- 端点注册表一表驱动：id、方法、URL 模板、必需参数、解析器、fixture 名。现有 32+ 端点全量入表（第 1、2 节清单）。
- 配置化项（生态矛盾点）：multimedia/log 路径前缀（带 mooc-ans/ 与旧形态）；isdrag 取值（Samueli924 用 3/4，hyskr 用 0，哪个被判有效播放未验证，M3 spike 实测）；videoFaceCaptureEnc 等附加参数按需开关。
- HTML 全部走 scraper，废正则切页。每页一个 parser struct + fixture 测试；解析失败抛 ParseDrift 并附与 fixture 的 diff，不再静默空串。
- cxfont 独立模块：font-cxsecret TTF 字形哈希到字符映射，自带 fixture（字体文件+乱码文本+期望明文）。参考 cxsecret_font.py 与 cxfont.rs。自动答题没有这层就是废的。
- 错误分类与退出码（保留旧语义 0/1/2/3/130，扩展 4/5）：

| 类别 | 语义 | 处置 | 退出码 |
|---|---|---|---|
| Transport | 网络/5xx/超时 | 读请求退避 4/15/45s 重试 | 1 |
| Auth | 登录失效 | 整账号重登一次 | 2 |
| Captcha | 9010/antispider | 账号暂停，人工解除 | 3 |
| Risk | 风控标记 | 账号暂停等人工 | 4 |
| ParseDrift | 端点改版 | 报 fixture diff | 1 |
| UncertainWrite | 写结果不确定 | 落 pending，不重放 | 1 |
| Unconfirmed | isPassed 未达成 | 退避后单次复查即停 | 5 |
| SIGINT | Ctrl+C | checkpoint 落盘退出 | 130 |

### 6.3 刷课引擎

作业模型：BrushJob(profile, course, policy) 分解为 TaskpointJob(knowledge, jobid, kind)，kind 为视频/音频/文档/阅读/测验；顺序按章节序；账号内并发默认 2、上限 4（Samueli924 jobs=4 出处）。

单视频执行流程：

1. knowledge/cards 取任务卡（num 0..6 试探）。
2. ananas/status 取 duration 与 dtoken，status==success 才继续。
3. 起点读服务端 PlayTime（重跑以服务端为准）。
4. 循环：等待 uniform(30,90)s → 构造 enc → multimedia/log 上报 → 检查 isPassed。
5. 每跳 checkpoint 写 SQLite（jobid、秒数、attempt、时间戳）。

~~~mermaid
stateDiagram-v2
  [*] --> Planned
  Planned --> Queued: 入队
  Queued --> Running: worker 认领
  Running --> Done: 服务端 isPassed
  Running --> Paused: 验证码/风控/人工/时间窗结束
  Paused --> Queued: 人工解除或窗口重开
  Running --> Failed: 传输错误
  Failed --> Queued: 退避后重排 attempts<5
  Failed --> Dead: attempts>=5
  Running --> Skipped: 服务端已通过或策略排除
  Done --> [*]
  Skipped --> [*]
  Dead --> [*]
~~~

每次转移一条 SQLite 事务；恢复等于读表重建。

事件与 attach：engine 事件（Progress、Passed、Captcha、Risk、Paused、Error）经 EventSink 发布。进程内走 tokio broadcast（TUI 与 CLI --watch 直连）；daemon 模式写 job_events 表加 tracing。TUI 支持两种 attach：进程内直连与读库尾随。

9010 人机协同流程：任一请求命中 9010/antispider → Captcha 事件 → 该账号全部 Running job 暂停 → TUI/CLI 显示验证码（processVerifyPng.ac 存 PNG，TUI 半块字符渲染，文件路径兜底）→ 人工输入 → html/processVerify.ac 提交 → 通过则恢复；连错 3 次置 RiskPaused 等人工。

完成语义：上报后 isPassed 未确认 → 标 Unconfirmed，退避后单次复查，不做重试轰炸（借鉴 hyskr 的 COMPLETION_UNCONFIRMED 语义）。

pacing 默认值，全部可配置、全部带出处：

| 项 | 默认 | 出处 |
|---|---|---|
| 上报间隔 | uniform(30,90)s，每跳重掷 | Samueli924 config_template.ini |
| 并发章节 | 2，上限 4 | Samueli924 jobs=4 |
| 倍速 | 1.0，上限 2.0 | FuckXuexitongPro README（倍速越高被风控盯上概率越大） |
| video-log 限速 | 2 req/s | Samueli924 video_log_limiter |
| 课程级最小间隔 | 4s | 本仓库 STUMIDDLE_MIN_INTERVAL |
| 历史查询重试 | 1.5s × 5 | Samueli924 record-list |

### 6.4 存储

~~~mermaid
erDiagram
  profiles ||--o{ sessions : has
  profiles ||--o{ courses : owns
  courses ||--o{ chapters : contains
  chapters ||--o{ taskpoints : contains
  profiles ||--o{ jobs : queues
  jobs ||--o{ taskpoint_jobs : splits
  jobs ||--o{ job_events : emits
  courses ||--o{ homework : has
  courses ||--o{ materials : has
  profiles ||--o{ notices : receives
  profiles ||--o{ pending_writes : holds
~~~

WAL 模式；job 逐跳事务写；job_events 滚动保留 7 天；answer_cache 沿用 7 天 TTL；pending_writes 表替代 ~/.xxsubmit/pending/ 目录。

### 6.5 daemon（xxtd）

- 配置：时间窗（默认 02:00–07:00）、账号并发、作业顺序（默认按作业 deadline）。
- 与 CLI/TUI 共享 SQLite（WAL + 文件锁）；控制命令写 control 表（pause/resume/stop）；单实例文件锁；tracing 滚动日志。v1 不做 socket IPC。

### 6.6 CLI 与 TUI

命令面为旧命令超集，弃用别名继续转发：

| 组 | 命令 |
|---|---|
| 账号 | login、logout、profile、migrate、doctor、status、whoami |
| 读 | courses、progress、chapters、hw list/show/info、notice、today、next、week、ics、materials、download、pan、exam list |
| 写 | hw probe/answer/export/submit/upload/audio |
| 刷 | brush plan/start/pause/resume/status/watch |
| 考试 | exam show/export/assist |

TUI 屏幕（ratatui，--tui 进入）：

~~~text
┌ xxt ──────────────────────────────────────────────┐
│ 账号 138**** │ 课程 36 │ 作业未交 4 │ 刷课进行 2   │
├───────────────────────────────┬───────────────────┤
│ 课程          进度     作业    │ 刷课              │
│ 高等数学(二)  62%      2 未交  │ ▶ 概率论 ch3      │
│ 大学英语      88%      0       │   58s ▕███░░░▏    │
│ 数据结构      41%      1 未交  │ ⏸ 大学物理 ch5    │
├───────────────────────────────┴───────────────────┤
│ 通知 3 未读 │ 课表：今天 2 节                        │
└───────────────────────────────────────────────────┘

┌ brush watch ─ 大学物理 ───────────────────────────┐
│ ch5.2 泊松分布视频  00:07:41/00:12:30 ▕███░░░░░░░  │
│ ch5.3 习题讲评文档  45%          ▕██░░░░░░░░░░░   │
│ 下一跳 38s │ isPassed 未达成 │ 上报 12 次全 200   │
│ 事件 18:02:11 Captcha 已解除（人工输入）           │
└──────────────────────────────────────────────────┘
~~~

### 6.7 考试 assist

- examcode/examlist 与 phone/preview 整卷导出（hyskr 端点证据）入注册表。
- assist：chromiumoxide 驱动本机 Chrome/Edge，注 cookie，导航 intoexamorwork；客观题自动点选；滑块与交卷人工确认。公开生态无交卷端点，不承诺 HTTP 化。

### 6.8 AI 实践

现状零证据：本仓库 grep 无命中，公开仓库无端点。M7 流程：ego-browser 抓包对比 work 流程差异 → 协议笔记 → 实现与测试。标注未验证。

## 7. 防封与风控

公开生态没有封号率、检测命中率、账号存活时长的任何数据（researcher 第 3 节结论）。上文 pacing 默认值全部来自生态源码引用，未经统计验证；首月按保守值跑并观察。

生态对抗痕迹供参考：ChaoXingDownload 作者称被超星针对性检测故混淆发布；cxmooc-tools（2763 star）与 chaoxing-signin（1834 star）已归档，原因未公开，不能归因为封号；FuckXuexitongPro 把风控命中当预期路径做了分步恢复引导。

~~~mermaid
sequenceDiagram
  participant E as engine
  participant P as proto
  participant U as TUI/CLI
  participant X as Chaoxing
  E->>P: 任意课程页请求
  P->>X: GET stucoursemiddle
  X-->>P: 9010 跳转
  P-->>E: Err(CaptchaNeeded)
  E->>E: 账号级暂停全部 job
  E->>U: Captcha 事件
  U->>X: GET processVerifyPng.ac 存 PNG
  U->>U: 显示图片，人工输入
  U->>P: POST html/processVerify.ac
  P->>X: 提交验证码
  X-->>P: 通过
  P-->>E: Ok
  E->>E: 恢复暂停的 job
~~~

## 8. 工程质量与测试

- fixture 回放：搬 tests/*.html，新录 knowledge/cards、api/work、ananas/status 响应；insta snapshot。
- proto 以 trait 注入：引擎全状态机用 fake proto + fake clock 走完（暂停-恢复-重跑-完成-失败各路径）。
- TUI buffer snapshot 测试。
- doctor --online 单请求契约探测（登录态 + courselistdata），CI 外人工跑。
- CI：GitHub Actions 六目标交叉编译（参照 hyskr 产物矩阵 linux/darwin/windows × amd64/arm64）+ cargo-deny + cargo audit。
- 端点改版只改注册表一行表项加一个 fixture。

## 9. 路线图

| 里程碑 | 交付物 | 验收 |
|---|---|---|
| M0 | workspace 骨架 + proto 登录/课程 + store | 六目标编译通过；login/whoami/courses 输出与旧 xxt --json 字段一致；12 个 fixture 解析测试绿 |
| M1 | 读侧全量（hw/notice/课表/资料/下载/章节/进度） | 各命令 --json 字段与旧版一致；课表本账号数据为空时用 mock 验收 |
| M2 | 写侧全量（全题型 submit/暂存/pending/题库/附件/音频） | dry-run 输出与旧版一致；真账号提交一门低风险作业往返成功 |
| M3 | 引擎 spike + v1 | spike：真账号单视频实测 isdrag 与路径前缀两套取值并记录结论；v1：视频/音频/文档/阅读 + checkpoint + brush status/watch |
| M4 | TUI | dashboard/monitor/captcha 三屏可用，snapshot 测试绿 |
| M5 | daemon | xxtd 时间窗内自动消化队列；TUI 只读 attach 可见进度 |
| M6 | 考试 assist | exam list/show/export + CDP 填答跑一次真实考试 |
| M7 | AI 实践 | 协议笔记 + 实现或明确的不可行结论 |

最难未知先行：M3 的 isdrag/路径 spike 排在引擎全量开发之前，spike 结论决定默认配置。

## 10. 明确不做

签到一切形态（手势/位置/二维码/拍照/人脸/代签）；HTTP 自动交卷；多租户、服务化、代刷；直播任务点进 backlog 不进 v1。

## 11. 未验证清单

| 项 | 状态 | 处置 |
|---|---|---|
| isdrag 取值（3/4 与 0 两说） | 生态两仓库矛盾 | M3 spike 实测 |
| multimedia/log 路径前缀 | 新旧两形态并存 | 配置化 + spike |
| AI 实践端点 | 无任何证据 | M7 抓包发现 |
| 考试交卷端点 | 公开生态无 | 人工交卷边界 |
| 封号率/检测命中率 | 无公开数据 | pacing 取保守默认 |
| ratatui Windows 兼容细项 | 未逐条读 issue | M0 在 Windows Terminal 与老 conhost 各跑一遍 |
| Rust Windows 单文件编译参数 | crt-static 常规做法，官方文档页未取到 | M0 构建时定 |
| Gitee 生态 | API 返回空 | 缺口记录 |

## 12. 引用

- scout 产物（本地路径与行号全量）：C:\Users\Administrator\.pi\agent\sessions\--C--Repos-xuexitong-submit--\subagent-artifacts\outputs\call_8b4823d3c1124b89aa6fca89_7Cfc_call_8b4823d3c1124b89aa6fca89\context.md
- researcher 生态数据（2026-12-07 GitHub API 与仓库原文）：Samueli924/chaoxing（api/base.py、api/live.py、config_template.ini）、hyskr/chaoxing-go（study.go、exam.go、client.go、go.mod）、ocsjs/ocsjs、CodFrm/cxmooc-tools、cxOrz/chaoxing-signin、aquamarine5/ChaoxingSignFaker、Dainoar/SuperAutoStudy、unraous/uxuescript、ColdThunder11/ChaoXingDownload、declanhe/FuckXuexitongPro、butlanys/chaoxing-go、liuyunfz/chaoxing_tool、eric-gitta-moore/chaoxing-sign-app、AneryCoft/course_helper、yuban10703/chaoxingsign
- crates.io 当日版本：tokio 1.54.1（2026-10-21）、reqwest 0.13.5（2026-09-08）、serde_json 1.0.157（2026-12-07）、ratatui 0.30.2（2026-06-19）
