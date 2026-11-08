# xxsubmit — 学习通（超星）CLI

终端里的学习通：查作业、传附件、按题型填答案、交作业、看课表/考试/通知/进度、
下资料、查题库、签到。登录与课程/作业列表复用
[xuexitong-cli](https://pypi.org/project/xuexitong-cli/)（`xxt`）的会话层，
和它共用同一份 `config.json` / `session_cookies.json`——`xxt status` 能查到登录态，
`xxsubmit` 就能用。

`xxt` 管读，`xxsubmit` 除了读，还补它不做的写侧：解析作答页（`work/dowork`）的
表单字段、上传附件到 `upload-ans`、按题型构造答案并提交。

## 安装

```bash
cd C:\Repos\xuexitong-submit
python -m pip install -e .
```

装完有 `xxsubmit` 命令；不装也能跑：

```bash
python xxsubmit.py status
python -m xuexitong_submit status
```

> 解释器：如果 shell 里的 `python` 是编辑器/工具链自带的 venv（没开
> system-site-packages），它看不到基础解释器里的 `xuexitong_mcp`。包的
> `xuexitong_submit/env.py` 在 import 时会把基础解释器的 site-packages 追加进
> `sys.path` 兜底，所以 venv 里也能跑；`xxsubmit` 命令本身装在基础解释器的
> Scripts 下。

## 功能矩阵

状态说明：**已验证**＝对真站跑通过并留下输出；**已验证（空数据）**＝接口通但本账号
没有数据；**未验证**＝代码按页面/公开协议实现，本账号缺条件实测（原因写在括号里）；
**不支持**＝明确不做，见文末边界声明。

| 子命令 | 作用 | 状态 |
|---|---|---|
| `status` | 登录态 / cookie 健康检查 | 已验证 |
| `whoami` | 姓名 / 学校 / uid / fid / 学期 | 已验证 |
| `courses [--all]` | 课程列表 | 已验证 |
| `hw [course]` | 未交作业（不给课名扫全部课程） | 已验证 |
| `hw-ls <course>` | 单门课作业全量（含已交） | 已验证 |
| `hw-info <course> <n>` | 作业详情（题量/满分/时间/得分） | 已验证 |
| `probe <course> <n>` | 作答页隐藏字段 / 题目 / 选项 / 上传凭据 | 已验证 |
| `today` | 今天的课 | 已验证（本账号课表接口返回 0 节课） |
| `week [--week N]` | 某一周的课 | 已验证（同上，空） |
| `next` | 接下来的课（全学期推算） | 已验证（同上，空） |
| `ics [--out]` | 导出学期课表 .ics | 已验证（同上，0 事件） |
| `exam` | 考试安排 | 已验证 |
| `notice [--unread]` | 通知中心 | 已验证 |
| `progress` | 各课章节任务点进度 | 已验证 |
| `chapters <course>` | 单课章节任务点明细 | 已验证 |
| `materials <course>` | 课程资料区（`--search` 递归搜） | 已验证 |
| `download <course>` | 下载资料到 `./downloads/<课名>/` | 已验证 |
| `pan` | 个人云盘列表 | 已验证 |
| `upload <file>...` | 上传附件，拿 objectid 与嵌入 HTML | 已验证 |
| `submit` | 提交/暂存作业（**先 `--dry-run`**） | 简答已验证；客观题字段构造已验证，编码未验证 |
| `answer` | 逐题查题库（只看不交） | 模块单测通过；真站待验（需可用题库配置） |
| `sign` | 签到（位置 / 二维码） | 未验证（本账号无进行中的签到活动） |

通用参数：`-v/--verbose`、`-q/--quiet`、`--timeout`（默认 30 秒）。
除 `ics`/`download` 外，各命令都支持 `--json`（`ics`/`download` 落盘并打印结果）。

退出码：`0` 成功 / `1` 一般错误（参数、解析、接口拒绝）/ `2` 未登录 /
`3` 触发 9010 反爬 / `130` Ctrl+C。

## 9010 反爬

学习通对 `mooc1.chaoxing.com/visit/stucoursemiddle`（课程中间页）有突发限流，
命中后返回 202 + 「【9010】操作异常，请稍后再试」的提示页。本 CLI 的处理：

1. **workEnc 会话缓存**：`stucoursemiddle` 是 `workEnc` 的唯一来源，也是 9010 的
   唯一触发点。`fetch_homework_cached()` 把每门课的 `workEnc/openc/enc` 缓存进
   `XxtSession`，同一课程会话内只打一次课程页，后续直接调 `work/list`。
   扫 36 门课从 36 次 stucoursemiddle 降到每门课 1 次。
2. **课程级限流**：同一 `XxtSession` 内两次 stucoursemiddle 强制间隔
   `STUMIDDLE_MIN_INTERVAL=4s`，批量扫描天然被摊开。
3. **退避阶梯**：`request_with_retry` 识别 9010（重定向到 antispider、URL 带
   antispider、或页面正文同时含「9010」与「验证码」），按 4s → 15s → 45s 退避重试；
   突发限流通常 10-30 秒自愈。
4. 仍被拦就抛 `AntiSpiderRequired`，退出码 3，并提示去
   <https://i.chaoxing.com> 用浏览器手动过图片验证码。
5. 程序不代过验证码（`client.fetch_antispider_captcha` 只用于把图取下来给人看）。

`notice`/`exam`/`pan` 走别的域名（`notice.chaoxing.com`、`mooc1-api`、
`pan-yz.cldisk.com`），不经过 stucoursemiddle，不受 9010 影响。

## submit：全题型

payload 字段一律从作答页 `submitForm` 的 `name=` 控件现场读，不手抄：
`build_request()` 按页面字段顺序遍历，只往 `answer{qid}` / `answerEditor{qid}{n}`
里填值，其余字段原样透传。所以页面结构变了（客观题换字段名）时，先跑 `probe`
看真实字段，再决定怎么填。

| 参数 | 说明 |
|---|---|
| `--text "..."` | 简答/论述正文。纯文本自动包成 `<p>`，含 HTML 标签则原样发送 |
| `--text-file path` | 从 UTF-8 文件读正文 |
| `--attach FILE` | 附件，可重复。上传后把 `<img class="ans-ued-img">`（图片）或 `<a>`（其他）拼进答案 |
| `--answer-json JSON\|PATH` | 内联 JSON 或文件：`{"qid": {"type": 0, "answer": "A"}}`；也接受 `{"qid": "文本"}` 与 `{"qid": {"text": "...", "attach": [...]}}` |
| `--choice qid=A[,B]` | 客观题。单选 `qid=B`，多选 `qid=A,D`，判断题 `qid=对`；也可直接给选项文本 |
| `--blank qid=答案` | 填空题。多空写 `qid.1=... --blank qid.2=...`，落到 `answerEditor{qid}{n}` |
| `--auto --answerer cfg.json` | 逐题查题库填答案，查不到的留空并警告 |
| `--temp-save` | 走暂存（`pyFlag=1`），不正式提交 |
| `--dry-run` | 只打印 URL 和 form 字段，不发请求 |

`--dry-run` 仍会上传 `--attach` 的附件——答案 HTML 里要用到 objectid，没有它拼不出 payload。

### 各题型的答案编码

| 题型 | answertype | 填什么 | 依据 |
|---|---|---|---|
| 单选 | 0 | 选项字母 `A` | 已交作业的「我的答案」实测就是 `A` |
| 多选 | 1 | 字母连写 `AD`（无分隔符） | 已交作业的「我的答案」实测是 `AD` |
| 判断 | 3 | `true` / `false` | **未验证**：本账号没有判断题作业。`--choice qid=对` 会转成 `true`，也可直接给 `true`/字母 |
| 填空 | 2 | 有 `answerEditor{qid}{n}` 就按空位填；没有就把各空按 `<p>` 拼进 `answer{qid}` | **未验证**：同上，无填空题作业可验 |
| 简答/论述 | 4/6 | HTML 正文 | 已验证（真页 dry-run） |
| 编程 | 9 | 按简答处理（HTML 正文） | 未验证 |

`--answer-json` 的 `"type"` 可以覆盖页面上的 `answertype{qid}`（比如把某题按多选提交），
覆盖值直接写进 payload，dry-run 里能看到。

## 题库（OCS AnswererWrapper 协议）

`answerer.py` 自己实现 OCS 的配置协议，不依赖 OCS 的 npm 包（那个包停在 4.0.1）。
配置是数组：

```json
[
  {
    "name": "mock-local",
    "url": "http://127.0.0.1:8765/lookup",
    "method": "POST",
    "headers": {"Content-Type": "application/x-www-form-urlencoded"},
    "data": {"q": "${title}", "options": "${options}", "type": "${type}"},
    "handler": "res => res.data.map(r => r.answer).join('')"
  }
]
```

`data` 里的占位符在请求前替换：`${title}` 题干纯文本、`${options}` 选项一行一个
（`A. engage`）、`${type}` 题型名、`${images}` 题干图片（作业页是纯文本，恒为空串）。
`method: GET` 走 query string；`headers` 的 `Content-Type` 含 `json` 时按 JSON 提交，
否则按表单提交。

`handler` 是对响应 JSON 求值的 JS 表达式，支持这个子集：

- 成员/下标：`res.data.answer`、`res.data[0].answer`
- 方法调用：`.map(fn)`、`.filter(fn)`、`.join(sep)`、`.trim()`、`.toLowerCase()`、
  `.toUpperCase()`、`.replace(a,b)`、`.split(sep)`、`.includes(x)`、`.length`
- 箭头函数与 function 体：`r => r.answer`、`function (res) { return res.data[0].answer }`
- 三元、`&&`、`||`、`!`、`===`/`==`/`!==`/`!=`、`<`/`>`、`+ - * / %`
- 字面量：字符串、数字、`true`/`false`/`null`、数组、对象

超出子集（`let`、`forEach`、模板字符串等）会抛 `HandlerError` 并说明卡在哪，
不会静默返回空答案。没配 `handler` 时按 `res.data.answer` → `res.answer` →
`res.data[0].answer` → `res.data` 的顺序自动试。

返回值归一：字符串直接用；数组取非空项按行拼；对象取 `answer`/`answers`/`result`/`data`。

本地缓存 `~/.xxsubmit/answer_cache.json`，key 是归一化后的题干，`--cache` 开启
（读+写）。缓存命中会标 `缓存(来源)`。

`answer` 只看不交：

```console
$ xxsubmit answer 面向对象程序设计 1 --answerer tests/answerer.example.json --cache
✓ [1] qid=<qid> (简答题) 第1题 //每道小题都是上传如下材料…
      → <p>mock 答案一：先建场景再挂脚本</p>   [mock-local]
✗ [2] qid=<qid> (简答题) 第2题
      → 题库没查到

2/5 道题在题库里查到答案
```

`submit --auto` 用同一个配置填 `answer{qid}`，查不到的题留空并警告，仍然走
`--dry-run` / `--temp-save` / 真交三档。

## 签到

签到走移动端接口（公开实现 exqlnet/chaoxing_sign、ziiing-lx/signscript 的同一套）：

```
预签  GET https://mobilelearn.chaoxing.com/newsign/preSign
        ?courseId=&classId=&activePrimaryId=&general=1&sys=1&ls=1&appType=15&activeId=
提交  GET https://mobilelearn.chaoxing.com/pptSign/stuSignajax
        位置：activeId&uid&fid&latitude&longitude&address&name&ifTiJiao=1
        二维码：enc&name&uid&fid
```

```bash
xxsubmit sign --active-id 1234567 --lat 23.05 --lon 113.39 --address "教学楼A" \
              --course-id <courseId> --class-id <classId>
xxsubmit sign --enc 0123456789abcdef0123456789abcdef --name 张三
```

`--active-id` 是签到活动 id（App 里「活动」详情或抓包里的 `activeId`）；`--enc` 是
二维码里的 32 位串。`--course-id/--class-id` 只用于预签，给了就调 `preSign`。
接口返回体原样打印，`--json` 输出 `{httpStatus, body, ok}`；没有成功标记就退出码 1。

**本账号没有进行中的签到活动**，所以这条线只验证到「端点可达 + 返回体如实打印」，
没有成功签到的记录。两次真站调用的原样返回：

```console
$ xxsubmit sign --active-id 1 --lat 23.05 --lon 113.39 --address "test" --json
✗ 签到接口没有返回成功标记（活动可能已结束、已签到或不在签到范围）
{
  "httpStatus": 200,
  "body": "无此签到活动",
  "ok": false
}
# 退出码 1

$ xxsubmit sign --enc 0123456789abcdef0123456789abcdef
HTTP 500
<html><head><title>500 Internal Server Error</title></head>…
# 退出码 1（enc 不存在时服务端直接 500，接口本身可达）
```

也就是说：`pptSign/stuSignajax` 收请求、按参数判定（`无此签到活动` 是它自己的
业务文案，不是反爬），成功路径（活动真在进行、坐标在范围内）没有实测样本。

## 两个真实样例

### 1. 简答题 dry-run

```console
$ xxsubmit submit 面向对象程序设计 1 --answer-json '{"<qid>": {"type": 4, "answer": "<p>答案1</p>"}}' --dry-run
· 作业 1：实验7（未交）
· 题目：<qid1>(简答题)、<qid2>(简答题)、...
[dry-run] 提交，未发送请求
POST https://mooc1.chaoxing.com/mooc-ans/work/addStudentWorkNewWeb?_classId=<classId>&courseid=<courseId>&token=<token>&totalQuestionNum=<totalQuestionNum>&wMicroNodeId=&ua=pc&formType=post&saveStatus=1&version=1

字段（21 个）：
  courseId            = <courseId>
  classId             = <classId>
  knowledgeid         = 0
  cpi                 = <cpi>
  workRelationId      = <workRelationId>
  workAnswerId        = <workAnswerId>
  jobid               =
  standardEnc         = <standardEnc>
  enc_work            = <enc_work>
  totalQuestionNum    = <totalQuestionNum>
  pyFlag              =
  answerwqbid         = <qid1>,<qid2>,...
  mooc2               = 1
  randomOptions       = false
  workTimesEnc        =
  answertype<qid>     = <type>
  answer<qid>         = <html>
```

### 2. 只读看板

```console
$ xxsubmit whoami
  姓名  <姓名>
  学校  <学校>
  uid   <uid>
  fid   <fid>
  学期  2026 第 1 学期

$ xxsubmit notice --limit 3
状态  时间         来源      标题
----  -----------  --------  ------------------------------------------------
已读  11-07 10:58  学习通知  作业:《商务英语（2026学年中山25级）》商务英语Unit 4 …
已读  11-07 10:20  学习通知  作业:《商务英语（2026学年中山25级）》商务英语Unit 1 …
已读  11-07 00:02  学习通知  作业结束提醒

$ xxsubmit materials 三维建模技术
类型  名称                    data_id
----  ----------------------  ----------
ppt   <文件名>.ppt            <data_id>
wmv   叉子_2021-04-07.wmv     326687447
url   Maya2020安装及破解方法  1150254111

$ xxsubmit download 三维建模技术 --search NURBS --out ./dl
· 下载 2NURBS建模_new.ppt …
✓ ./dl/2NURBS建模_new.ppt  (10913KB)
```

## 与 xxt / OCS 的边界

`xxt`（xuexitong-cli）负责登录、cookie、课程/作业列表/详情、课表、考试、通知、
进度、章节、资料、云盘——`xxsubmit` 的读侧全部调它的方法，不重写协议，
所以两边看到的数据必然一致，cookie 也只有一份。

`xxsubmit` 独占的部分：作答页（`work/dowork`）表单解析、附件上传、
多题型答案构造与提交、题库查询、签到。

OCS（ocsjs）只借协议：`AnswererWrapper` 的配置格式和 handler 写法，
不装它的 npm 包、不跑它的浏览器脚本。

## 明确不做

- 视频任务点播放、倍速解除、PPT 翻页、长时阅读计时：DOM 强依赖，要真浏览器
  （OCS 那套脚本干的事），HTTP 层面没有稳定端点。
- font-cxsecret 字体解密：遇到乱码再说。
- 讨论、抢答、收件箱回复：没有稳定端点。
- 不依赖 OCS 的 npm 包（版本停在 4.0.1），协议自己实现。
- 不代过 9010 验证码：只提示，不自动打码。

## 致谢与参考

本项目不引入以下任何代码，仅参考其接口协议与行为实现，全部标注来源：

| 项目 | 借了什么 | 链接 |
|---|---|---|
| [xuexitong-cli](https://pypi.org/project/xuexitong-cli/) (`xxt`) | 登录会话、cookie 管理、课程/作业/考试/通知/进度/章节/资料/云盘的只读接口。xxsubmit 的读侧全部复用它的 `ChaoxingClient`，不重写协议。 | PyPI `xuexitong-cli`，本机 site-packages 包名 `xuexitong_mcp` |
| [ocsjs/ocsjs](https://github.com/ocsjs/ocsjs) (OCS 网课助手) | 题库配置协议 `AnswererWrapper` 的 JSON 契约（`url/name/method/headers/data/handler` + `${title}/${options}/${type}/${images}` 占位符）和 handler 表达式子集的实现思路。OCS 的 npm 包停在 4.0.1、仓库已到 5.4.0，所以只借协议不装包。 | packages/core/src/core/answer-wrapper/ |
| [aglorice/new_xxt](https://github.com/aglorice/new_xxt) | `addStudentWorkNewWeb` 提交体的题型映射表（`answertype` 0/1/2/3/4/6/8/9 ↔ 单选/多选/填空/判断/简答/论述/其他/编程）和字段命名规律（`answer{qid}`、`answertype{qid}`、`answerEditor{qid}{n}`）。 | my_xxt/answer_type.py |
| [smallwhiteman/xuexitong-homework-submit-skill](https://github.com/smallwhiteman/xuexitong-homework-submit-skill) | 作业附件走图床 URL 嵌入 `<img src>` 的思路（`notice.chaoxing.com/pc/files/uploadNoticeFile` 路径），验证了"附件=URL 嵌入 answer HTML"这一约定。 | xuexitong_hw_pipeline.py |
| [exqlnet/chaoxing_sign](https://github.com/exqlnet/chaoxing_sign) / [ziiing-lx/signscript](https://github.com/ziiing-lx/signscript) | 签到移动端接口：`preSign` + `pptSign/stuSignajax` 的 URL、参数名（`activeId/enc/latitude/longitude/address/name/uid/fid`）。 | 各自的 README/源码 |
| [HEDBS/chaoxing-sign](https://github.com/HEDBS/chaoxing-sign) | 同上，签到接口的交叉验证来源。 | README |

OCS 页面 JS 侧（视频倍速解除、PPT 翻页、选项打乱点击、字体解密）与 HTTP 层无关，
本项目明确不做；见「明确不做」一节。

## 开发

```bash
python -m unittest discover -s tests -v     # 单元测试（不联网）
python tests/mock_answerer.py --port 8765   # 本地 mock 题库（answer/--auto 端到端用）
```

`tests/answerer.example.json` 是配套的题库配置，`tests/mock_bank.json` 是答案库
（按题干关键词命中）。
