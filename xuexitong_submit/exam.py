"""考试子命令：CDP 启浏览器 → 注入 chaoxing cookie → 过滑块 → 抓考试页数据。

滑块（GeeTest）只能用户手动过——CLI 等它过完、页面跳到 reVersionTestStartNew，
然后从页面 JS 变量里抽题目和 enc，存成 JSON 供后续 CLI 使用。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .cdp import Browser, CdpError, find_browser, launch_browser
from .nav import session_for
from .render import emit_json

# ---------------------------------------------------------------- enter

def cmd_exam_enter(args) -> int:
    """启动浏览器 → 注入 cookie → 开考试入口 → 等用户过滑块 → 抓题目。"""
    sess = session_for(args)
    client = sess.client

    # 1. 从通知拿 intoexamorwork URL
    url = _find_exam_url(client, args.exam_id)
    if not url:
        print(f"考试 {args.exam_id} 在通知里找不到入口 URL")
        return 1
    print(f"入口 URL: {url[:120]}")

    # 2. 启浏览器（如果没指定就用已开的）
    browser_path = args.browser
    if not browser_path:
        found = find_browser()
        if found:
            browser_path = found[0]
            print(f"检测到浏览器: {browser_path}")
        else:
            print("没找到浏览器，请用 --browser 指定路径")
            return 1

    # 3. 启动带 CDP 的浏览器
    print(f"启动浏览器（CDP 端口 {args.port}）…")
    launch_browser(browser_path, port=args.port)
    time.sleep(2)  # 等浏览器起来

    # 4. 注入 chaoxing cookie
    cookies: dict[str, str] = {
        str(c.name): str(c.value) for c in client.session.cookies
    }
    print(f"注入 {len(cookies)} 个 cookie 到 .chaoxing.com")

    with Browser(f"http://localhost:{args.port}") as br:
        br.set_cookies(cookies, ".chaoxing.com")

        # 5. 导航到考试入口
        print("打开考试入口…")
        br.navigate(url)

        # 6. 等滑块过完、页面跳到 reVersionTestStartNew
        print("等待过滑块…（手动过，浏览器里操作）")
        try:
            br.wait_for(
                "location.href.includes('reVersionTestStartNew') || "
                "location.href.includes('exam/test/look')",
                timeout=args.wait,
                poll=1.5,
                desc="考试页加载")
        except CdpError as exc:
            print(f"等待超时: {exc}")
            print("可以试试再跑一次，或加 --wait 600")
            return 1

        final_url = br.get_url()
        print(f"进入: {final_url[:150]}")

        if "exam/test/look" in final_url:
            print("这是 look 页（已交卷/结果页），没有题目可抓")
            return 0

        # 7. 抓考试数据：enc、questionId、选项、uuid
        print("提取考试数据…")
        data = br.evaluate("""(() => {
            const result = {};
            // enc / openc
            result.enc = document.querySelector('#enc')?.value || '';
            result.openc = document.querySelector('#openc')?.value || '';
            // 所有 answer* hidden inputs
            result.answers = {};
            document.querySelectorAll('input[name^="answer"]').forEach(el => {
                result.answers[el.name] = el.value;
            });
            // 所有 span.addChoice
            result.choices = [];
            document.querySelectorAll('span.addChoice').forEach(el => {
                result.choices.push({
                    class: el.className,
                    data: el.getAttribute('data') || '',
                    text: (el.textContent || '').trim(),
                });
            });
            // questionId
            result.questionIds = [];
            document.querySelectorAll('[id^="question"], [data-questionid]').forEach(el => {
                const qid = el.getAttribute('data-questionid') || el.id;
                if (qid) result.questionIds.push(qid);
            });
            // 音频
            result.audio = [];
            document.querySelectorAll('.ans-insertaudio-module').forEach(el => {
                result.audio.push({
                    objectid: el.getAttribute('data') || '',
                });
            });
            result.title = document.title;
            result.url = location.href;
            return result;
        })()""")

        # 8. 存到本地
        out_path = Path(args.out) if args.out else Path(f".tmp_pages/exam-{args.exam_id}.json")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "examId": args.exam_id,
            "courseId": args.course_id,
            "classId": args.class_id,
            "url": final_url,
            "data": data,
            "timestamp": int(time.time()),
        }
        try:
            out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                encoding="utf-8")
        except OSError as exc:
            raise CdpError(f"写文件失败 {out_path}: {exc}") from exc
        print(f"已存: {out_path} ({out_path.stat().st_size} bytes)")

        if args.json:
            emit_json(payload)
        else:
            _print_exam_data(data)
    return 0


# ---------------------------------------------------------------- show

def cmd_exam_show(args) -> int:
    """查看 exam enter 抓到的考试数据。"""
    path = Path(args.data) if args.data else Path(f".tmp_pages/exam-{args.exam_id}.json")
    if not path.exists():
        print(f"文件不存在: {path}，先跑 exam enter")
        return 1
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CdpError(f"读取 {path} 失败: {exc}") from exc
    data: dict = payload.get("data") or {}
    if args.json:
        emit_json(payload)
        return 0
    _print_exam_data(data)
    print(f"\n文件: {path}  url: {payload.get('url', '')[:120]}")
    return 0


# ---------------------------------------------------------------- 内部

def _find_exam_url(client, exam_id: str) -> str | None:
    """从通知附件里找指定 examId 的 intoexamorwork URL。"""
    items = client.fetch_notices(limit=50)
    for it in items:
        att = it.get("attachment") or ""
        if "exam" not in att:
            continue
        try:
            for a in json.loads(att):
                w = a.get("att_web") or {}
                if (w.get("examOrWork") == "exam"
                        and str(w.get("examOrWorkId", "")) == str(exam_id)):
                    return w.get("url")
        except (json.JSONDecodeError, TypeError):
            continue
    return None


def _print_exam_data(data: dict) -> None:
    """打印抓到的考试数据摘要。"""
    answers = data.get("answers", {})
    choices = data.get("choices", [])
    audio = data.get("audio", [])
    print(f"标题: {data.get('title', '?')}")
    print(f"enc: {data.get('enc', '?')[:40]}…")
    print(f"答案字段: {len(answers)} 个")
    print(f"选项元素: {len(choices)} 个")
    if audio:
        print(f"音频: {len(audio)} 个 (objectid: {audio[0].get('objectid', '?')})")
    if answers:
        print("\n答案字段（前 10）:")
        for k, v in list(answers.items())[:10]:
            print(f"  {k} = {v[:60]}")


# ---------------------------------------------------------------- submit
def cmd_exam_submit(args) -> int:
    """把答案写回浏览器里的考试页。需要先 exam enter 进过考试页。"""
    choices = _parse_choices(args.choice)
    if not choices:
        print("没有答案，用 --choice qid=A 指定")
        return 1

    with Browser(f"http://localhost:{args.port}") as br:
        url = br.get_url()
        if "reVersionTestStartNew" not in url and "exam/test" not in url:
            print(f"当前页不是考试页: {url[:100]}")
            print("先跑 exam enter")
            return 1

        for qid, letters in choices.items():
            for letter in letters:
                js = f"""(() => {{
                    const spans = document.querySelectorAll(
                        'span.addChoice[class*="{qid}"][data="{letter}"]');
                    if (spans.length === 0) return "notfound";
                    spans[0].click();
                    return "ok";
                }})()"""
                result = br.evaluate(js)
                status = "✓" if result == "ok" else "✗"
                print(f"{status} {qid} → {letter} ({result})")
                if result == "notfound":
                    js2 = f"""(() => {{
                        const inputs = document.querySelectorAll(
                            'input[name^="answer{qid}"]');
                        if (!inputs.length) return "no-input";
                        const name = inputs[0].name;
                        const uuid = name.replace("answer{qid}", "");
                        const span = document.querySelector(
                            'span.addChoice[class*="' + uuid + '"][data="{letter}"]');
                        if (span) {{ span.click(); return "ok-via-uuid"; }}
                        return "no-span";
                    }})()"""
                    r2 = br.evaluate(js2)
                    print(f"  重试 via uuid: {r2}")

        if args.temp_save:
            print("\n暂存模式：答案已写入，未点交卷")
        else:
            print("\n答案已写入。要交卷在浏览器里点交卷，或加 --temp-save")
        return 0

def _parse_choices(raw: list[str]) -> dict[str, list[str]]:
    """--choice qid=A[,B,C] → {qid: [A,B,C]}"""
    out = {}
    for item in raw:
        if "=" not in item:
            continue
        qid, letters = item.split("=", 1)
        out.setdefault(qid.strip(), []).extend(
            [x.strip().upper() for x in letters.split(",") if x.strip()])
    return out
