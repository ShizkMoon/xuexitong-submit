// cx.mjs：学习通（超星）作业 CLI，跑在 ego-browser 的 Node 运行时里。
//
// 调用方式：
//   agent:  ego-browser nodejs -e "globalThis.__cxArgs=['works','--course','面向对象']; await import('file:///C:/Repos/xuexitong-submit/cx.mjs')"
//   人:     ./cx works --course 面向对象        （用 cx / cx.ps1 wrapper）
//   本机:   node cx.mjs pdf <objectid>          （pdf 不碰浏览器）
//
// 每条命令自己导航到需要的页面，参数只从命令行来，可重复跑，无隐式状态。
// 所有命令支持 --json 输出结构化包络；错误带稳定 code（见 cx-lib ERR）。

import { readFile, writeFile, mkdir, readdir, unlink } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { basename, extname, isAbsolute, resolve, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  ERR, CxError, fail, exitCodeFor, usageFor,
  parseArgs, matchSpec,
  courseSpecIsIdPair, courseSpecIsId, parseCoursePair,
  requireFlag, questionCount, validateAnswers,
  envelope, errorEnvelope, emit, emitError,
  renderTable, step,
} from './cx-lib.mjs';

const SPACE_NAME = 'chaoxing-homework';
const PAGE_LABEL = 'p1';
const COURSE_URL = 'https://mooc1-2.chaoxing.com/visit/stucoursemiddle';
// cpi 来自作答页表单，跟账号绑定，不写死在源里；需要时 CX_CPI=<值> 传入。
const CPI = process.env.CX_CPI ?? '';
// 云盘预览图前缀：objectid 推不出来，只能写死或 --base 指定。
const PDF_BASE = 'https://s3.cldisk.com/sv-w9/doc/08/7e/24';
const SCRIPT_DIR = fileURLToPath(new URL('.', import.meta.url));
const DEFAULT_QUESTIONS = 5;

const USAGE = `cx：学习通作业 CLI（ego-browser）

agent 调用：ego-browser nodejs -e "globalThis.__cxArgs=['<命令>','<参数>',...]; await import('file:///C:/Repos/xuexitong-submit/cx.mjs')"
人调用：    ./cx <命令> [参数]      （cx 是 MSYS bash wrapper，cx.ps1 是 pwsh 版）

命令：
  status [--json]                              检查登录态，打印用户名
  courses [--json]                             列已加入课程：id、clazz、名称、教师、未完成数
  works --course <spec> [--json]               课程页→作业 tab，打印 名称|状态|截止
  work --course --work <spec> [--questions N] [--json]
      从列表点开真实做作业链接，打印题数、每题字数与图数（只读）
  fill --course --work --answers <file> [--questions N] [--submit] [--json]
      按题序 setContent + 上传插图。--submit 在同页面直接提交，不重导航
  submit --course --work [--questions N] [--json]
      关残留对话框→校验非空→提交→确定→回列表核对状态。仅服务端已暂存时用
  pdf <objectid> [outdir] [--base <前缀>]      顺序取 thumb/1..N.png，404 停
  spec [--json]                                输出机器可读 manifest（agent 自发现接口）
  <命令> --help                                该命令用法

--course 三种形态：'面向对象'（名称，经列表解析）、'266584861/155231850'（id/clazz）、'266584861'（裸 id，自动补 clazz）。
--work 用名称子串，精确命中优先，歧义报错并列候选。
answers.json：[{"text":"<p>…</p>","images":["C:/…/a.jpg"]}]，相对路径按 ${SCRIPT_DIR} 解析。
`;

// ---------- 浏览器基础 ----------

async function openPage() {
  const task = await taskSpace(SPACE_NAME);
  return task.page(PAGE_LABEL);
}

function courseTabUrl(course, clazz) {
  return `${COURSE_URL}?courseid=${course}&clazzid=${clazz}&vc=1&cpi=${CPI}`;
}

function resolvePath(p) {
  return isAbsolute(p) ? p : resolve(SCRIPT_DIR, p);
}

// 课程页的“作业”tab 是 onclick，点了才带 enc 跳 getAllWork。
// 按精确文本找，避免误中“作业统计”。
async function openWorkList(page, course, clazz) {
  await page.goto(courseTabUrl(course, clazz));
  try { await page.waitForLoadState('load', { timeout: 20000 }); }
  catch { await page.waitForLoadState('domcontentloaded', { timeout: 10000 }); }
  const landed = await page.evaluate(() => location.href);
  if (landed.includes('passport')) {
    fail(ERR.NOT_LOGGED_IN, `未登录或会话过期：课程页被重定向到 ${landed.slice(0, 120)}，先跑 status 确认`);
  }
  await page.waitForTimeout(1000);
  const opened = await page.evaluate(() => {
    const exact = [...document.querySelectorAll('a, li, span')].filter(
      (el) => (el.textContent || '').replace(/\s+/g, '') === '作业' && el.offsetParent,
    );
    if (exact.length === 0) return false;
    const innermost = exact.find((el) => !exact.some((o) => o !== el && el.contains(o)));
    (innermost || exact[0]).click();
    return true;
  });
  if (!opened) fail(ERR.NOT_FOUND, '课程页上找不到“作业”tab，页面结构可能变了');
  await page.waitForSelector('div.ulDiv', { state: 'visible' });
  await page.waitForTimeout(300);
}

// ---------- 课程列表 ----------

// 课程列表走 mooc1-2 的 visit/courses——i.mooc 是今日课程，不含全部。
async function listCourses(page) {
  await page.goto('https://mooc1-2.chaoxing.com/visit/courses?t=' + Date.now());
  await page.waitForLoadState('load');
  await page.waitForTimeout(3000);
  const landed = await page.evaluate(() => location.href);
  if (landed.includes('passport')) {
    fail(ERR.NOT_LOGGED_IN, '未登录：课程列表被重定向到 passport');
  }
  const courses = await page.evaluate(() => {
    const seen = new Map();
    for (const li of document.querySelectorAll('li.courseItem, [class*="courseItem"]')) {
      const nameEl = li.querySelector('a.courseName, .courseName');
      const hrefEl = li.querySelector('a[href*="courseid"]');
      if (!hrefEl) continue;
      const m = hrefEl.href.match(/courseid=(\d+).*?clazzid=(\d+)/);
      if (!m) continue;
      const key = m[1] + '/' + m[2];
      if (seen.has(key)) continue;
      const teacherEl = li.querySelector('[class*="teacher"], [class*="Tea"]');
      seen.set(key, {
        courseId: m[1],
        clazzId: m[2],
        name: (nameEl ? nameEl.textContent : '').trim().slice(0, 40) || key,
        teacher: (teacherEl ? teacherEl.textContent : '').trim().slice(0, 20),
      });
    }
    return [...seen.values()];
  });
  if (courses.length === 0) fail(ERR.NOT_FOUND, '课程列表为空，页面结构可能变了');
  return courses;
}

// 把 --course spec 解析成 { course, clazz, resolvedBy }。
// 名称 → 拉 courses 匹配；id/clazz → 直接用；裸 id → 拉列表补 clazz。
async function resolveCourse(page, spec, flags) {
  if (courseSpecIsIdPair(spec)) {
    const { course, clazz } = parseCoursePair(spec);
    return { course, clazz, resolvedBy: 'idpair' };
  }
  const courses = await listCourses(page);
  if (courseSpecIsId(spec)) {
    const found = courses.find((c) => c.courseId === spec);
    if (!found) {
      fail(ERR.NOT_FOUND, `课程 id ${spec} 不在已加入列表里，跑 cx courses 看现有`);
    }
    return { course: found.courseId, clazz: found.clazzId, resolvedBy: 'id', name: found.name };
  }
  const hit = matchSpec(courses, spec, '课程');
  return { course: hit.courseId, clazz: hit.clazzId, resolvedBy: 'name', name: hit.name };
}

// ---------- 作业页 ----------

async function readWorkRows(page) {
  return page.evaluate(() => {
    const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
    return [...document.querySelectorAll('div.ulDiv > ul > li')]
      .map((li) => {
        const titleAnchor = li.querySelector('.titTxt a');
        if (!titleAnchor) return null;
        const name = (titleAnchor.getAttribute('title') || titleAnchor.textContent || '').trim();
        const statusEl = li.querySelector('strong');
        const deadlineSpan = [...li.querySelectorAll('span.pt5')].find((s) => (s.textContent || '').includes('截止时间'));
        const actionAnchor = li.querySelector('.titOper a');
        return {
          name,
          status: statusEl ? statusEl.textContent.trim() : '',
          deadline: deadlineSpan ? clean(deadlineSpan.textContent).replace(/^截止时间[：:]\s*/, '') : '',
          action: actionAnchor ? clean(actionAnchor.textContent) : '',
          workId: titleAnchor.getAttribute('data') || '',
        };
      })
      .filter((row) => row && row.name);
  });
}

async function waitForEditors(page, expected) {
  const deadline = Date.now() + 20000;
  let seen = 0;
  let previous = -1;
  while (Date.now() < deadline) {
    seen = await page.evaluate(() => (window.UE ? Object.keys(window.UE.instants || {}).length : 0));
    if (seen > 0 && seen >= expected && seen === previous) return seen;
    previous = seen;
    await page.waitForTimeout(200);
  }
  if (seen === 0) fail(ERR.TIMEOUT, '20 秒内页面上没出现 UE 编辑器。可能是“查看”页（只读），或页面没打开');
  fail(ERR.TIMEOUT, `20 秒内没等到稳定的 ${expected} 个编辑器（当前 ${seen} 个），用 --questions ${seen} 指定`);
}

async function clickWork(page, row, expected) {
  const clicked = await page.evaluate((target) => {
    const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
    for (const li of document.querySelectorAll('div.ulDiv > ul > li')) {
      const titleAnchor = li.querySelector('.titTxt a');
      if (!titleAnchor) continue;
      const name = (titleAnchor.getAttribute('title') || titleAnchor.textContent || '').trim();
      if (name !== target) continue;
      const actionAnchor = li.querySelector('.titOper a');
      if (!actionAnchor) return { ok: false, reason: '该作业没有操作链接' };
      actionAnchor.scrollIntoView();
      actionAnchor.click();
      return { ok: true, action: clean(actionAnchor.textContent) };
    }
    return { ok: false, reason: '列表里找不到该作业' };
  }, row.name);
  if (!clicked.ok) fail(ERR.NOT_FOUND, `打不开 ${row.name}：${clicked.reason}`);
  await page.waitForLoadState('load');
  await waitForEditors(page, expected);
  await page.waitForTimeout(500);
  return clicked.action;
}

async function editorDigest(page) {
  return page.evaluate(() => {
    const instants = (window.UE && window.UE.instants) || {};
    const keys = Object.keys(instants).sort(
      (a, b) => Number(a.replace(/\D/g, '')) - Number(b.replace(/\D/g, '')),
    );
    return keys.map((key) => {
      const html = instants[key].getContent() || '';
      const text = html.replace(/<[^>]+>/g, ' ').replace(/&nbsp;/g, ' ');
      const srcMatch = html.match(/<img[^>]*src=["']([^"']+)["']/i);
      return {
        key,
        chars: text.replace(/\s+/g, ' ').trim().length,
        imgs: (html.match(/<img/gi) || []).length,
        firstSrc: srcMatch ? srcMatch[1] : '',
      };
    });
  });
}

async function readQuestions(page) {
  const digest = await editorDigest(page);
  return digest.map((row, index) => ({ index: index + 1, ...row }));
}

// ---------- 上传与填答 ----------

function mimeFor(path) {
  const ext = extname(path).toLowerCase();
  if (ext === '.png') return 'image/png';
  if (ext === '.gif') return 'image/gif';
  if (ext === '.webp') return 'image/webp';
  return 'image/jpeg';
}

async function uploadImage(page, editorKey, filePath) {
  if (!existsSync(filePath)) fail(ERR.NOT_FOUND, `图片不存在：${filePath}`);
  const base64 = (await readFile(filePath)).toString('base64');
  const result = await page.evaluate(
    async ({ key, b64, name, mime }) => {
      const editor = window.UE.instants[key];
      if (!editor) return { ok: false, reason: `找不到编辑器 ${key}` };
      const endpoint = editor.getOpt('imageUrl');
      if (!endpoint) return { ok: false, reason: '编辑器没有 imageUrl' };
      const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
      const form = new FormData();
      form.append('upfile', new Blob([bytes], { type: mime }), name);
      const response = await fetch(endpoint, { method: 'POST', body: form, credentials: 'include' });
      const body = await response.text();
      let json = null;
      try { json = JSON.parse(body); } catch { json = null; }
      if (!json) return { ok: false, reason: `HTTP ${response.status} 非 JSON：${body.slice(0, 200)}` };
      if (json.state !== 'SUCCESS' || !json.url) return { ok: false, reason: JSON.stringify(json).slice(0, 200) };
      return { ok: true, url: json.url };
    },
    { key: editorKey, b64: base64, name: basename(filePath), mime: mimeFor(filePath) },
  );
  if (!result.ok) fail(ERR.INTERNAL, `上传 ${basename(filePath)} 失败：${result.reason}`);
  return result.url;
}

async function writeAnswer(page, question, answer) {
  const images = Array.isArray(answer.images) ? answer.images : [];
  const text = typeof answer.text === 'string' ? answer.text : '';
  if (!text && images.length === 0) {
    fail(ERR.BAD_ANSWERS, `第 ${question.index} 题既没有 text 也没有 images`);
  }
  const urls = [];
  for (const image of images) {
    urls.push(await uploadImage(page, question.key, resolvePath(image)));
    step(`第 ${question.index} 题 图上传 ${basename(image)} → ${urls[urls.length - 1]}`);
  }
  const html = text + urls.map((u) => `<p><img src="${u}" width="700"/></p>`).join('');
  const applied = await page.evaluate(
    ({ key, html }) => {
      const editor = window.UE.instants[key];
      editor.setContent(html);
      const content = editor.getContent();
      const plain = content.replace(/<[^>]+>/g, ' ').replace(/&nbsp;/g, ' ');
      const srcMatch = content.match(/<img[^>]*src=["']([^"']+)["']/i);
      return {
        chars: plain.replace(/\s+/g, ' ').trim().length,
        imgs: (content.match(/<img/gi) || []).length,
        firstSrc: srcMatch ? srcMatch[1] : '',
        htmlLength: content.length,
      };
    },
    { key: question.key, html },
  );
  return { ...applied, uploaded: urls.length };
}

// ---------- 提交 ----------

async function closeStrayDialogs(page) {
  return page.evaluate(() => {
    let closed = 0;
    for (const dialog of document.querySelectorAll('.edui-dialog')) {
      if (!dialog.offsetParent) continue;
      const button = dialog.querySelector('.edui-dialog-closebutton .edui-button-body');
      if (button) { button.click(); closed += 1; }
    }
    return closed;
  });
}

// fill --submit 和独立 submit 共用这一段，保证在同一个 page 上提交。
async function submitCurrentPage(page, row, course, clazz) {
  const closed = await closeStrayDialogs(page);
  if (closed > 0) step(`关掉 ${closed} 个残留对话框`);
  await page.waitForTimeout(800);
  const editors = await editorDigest(page);
  if (editors.length === 0) fail(ERR.EMPTY_SUBMIT, '作业页上没有 UE 编辑器，拒绝提交');
  const blank = editors.filter((item) => item.chars === 0 && item.imgs === 0);
  if (blank.length === editors.length) {
    fail(ERR.EMPTY_SUBMIT, `编辑器为空（${editors.length} 个全空），拒绝提交。刚填的答案要用 fill --submit，独立 submit 只在服务端已暂存时可用`);
  }
  if (blank.length > 0) step(`警告：${blank.map((item) => item.key).join('、')} 为空编辑器，仍然提交`);
  const hasSubmit = await page.evaluate(() =>
    [...document.querySelectorAll('a')].some((a) => (a.textContent || '').trim() === '提交作业'),
  );
  if (!hasSubmit) fail(ERR.NOT_FOUND, `${row.name} 页面上没有“提交作业”链接（可能已提交，只有保存修改）`);
  await page.evaluate(() => {
    [...document.querySelectorAll('a')].find((a) => (a.textContent || '').trim() === '提交作业').scrollIntoView();
  });
  await page.waitForTimeout(500);
  const receipt = await page.click('a:has-text("提交作业")', { force: true });
  step('提交回执 ' + JSON.stringify(receipt ?? null).slice(0, 200));
  await page.waitForTimeout(2000);
  const confirmed = await page.evaluate(() => {
    const anchors = [...document.querySelectorAll('a')].filter((a) => (a.textContent || '').trim() === '确定');
    const anchor = anchors.find((a) => a.offsetParent);
    if (!anchor) return { ok: false, count: anchors.length };
    anchor.click();
    return { ok: true, count: anchors.length };
  });
  if (!confirmed.ok) fail(ERR.NOT_FOUND, `没找到确认框的“确定”链接（找到 ${confirmed.count} 个不可见）`);
  await page.waitForTimeout(4000);
  await openWorkList(page, course, clazz);
  const after = matchSpec(await readWorkRows(page), row.name);
  if (after.status !== '待批阅') fail(ERR.INTERNAL, `提交后状态是“${after.status}”，不是待批阅`);
  return after;
}

// ---------- pdf ----------

async function clearOldPages(outdir) {
  let entries;
  try { entries = await readdir(outdir); } catch (e) { if (e.code === 'ENOENT') return 0; throw e; }
  let removed = 0;
  for (const name of entries) {
    if (!/^\d{3}\.png$/.test(name)) continue;
    await unlink(join(outdir, name)); removed += 1;
  }
  return removed;
}

// ---------- 命令实现 ----------

async function commandStatus(flags) {
  const page = await openPage();
  await page.goto('https://i.chaoxing.com');
  await page.waitForLoadState('load');
  await page.waitForTimeout(1500);
  const state = await page.evaluate(() => {
    const nameEl = document.querySelector('.user-name');
    return { name: nameEl ? nameEl.textContent.trim() : '', url: location.href };
  });
  if (!state.name) fail(ERR.NOT_LOGGED_IN, `未登录（${state.url}）`);
  if (flags.json) { emit('status', { loggedIn: true, user: state.name }, flags); return; }
  console.log(`已登录 ${state.name}`);
}

async function commandCourses(flags) {
  const page = await openPage();
  const courses = await listCourses(page);
  if (flags.json) { emit('courses', { courses }, flags); return; }
  console.log(renderTable(courses, [
    { key: 'name', title: '名称' },
    { key: 'teacher', title: '教师' },
    { key: 'courseId', title: 'courseId' },
    { key: 'clazzId', title: 'clazzId' },
  ]));
}

async function commandWorks(flags) {
  const courseSpec = requireFlag(flags, 'course', 'works');
  const page = await openPage();
  const { course, clazz, resolvedBy, name: courseName } = await resolveCourse(page, courseSpec, flags);
  step(`课程 ${courseSpec} → ${courseName || course + '/' + clazz}（${resolvedBy}）`);
  await openWorkList(page, course, clazz);
  const rows = await readWorkRows(page);
  if (rows.length === 0) fail(ERR.NOT_FOUND, '作业列表是空的，页面结构可能变了');
  if (flags.json) { emit('works', { course: { id: course, clazz, name: courseName || '' }, works: rows }, flags); return; }
  console.log(renderTable(rows, [
    { key: 'name', title: '名称' },
    { key: 'status', title: '状态' },
    { key: 'deadline', title: '截止' },
  ]));
}

async function commandWork(flags) {
  const courseSpec = requireFlag(flags, 'course', 'work');
  const workSpec = requireFlag(flags, 'work', 'work');
  const expected = questionCount(flags) ?? DEFAULT_QUESTIONS;
  const page = await openPage();
  const { course, clazz, name: courseName } = await resolveCourse(page, courseSpec, flags);
  await openWorkList(page, course, clazz);
  const row = matchSpec(await readWorkRows(page), workSpec);
  const action = await clickWork(page, row, expected);
  const questions = await readQuestions(page);
  if (flags.json) {
    emit('work', { work: row, action, questions, course: { id: course, clazz, name: courseName || '' } }, flags);
    return;
  }
  console.log(`作业 ${row.name}（${row.status}，截止 ${row.deadline}，列表动作 ${action}）`);
  console.log(`题数 ${questions.length}`);
  for (const q of questions) {
    console.log(`#${q.index} 字数 ${q.chars} 图 ${q.imgs}${q.firstSrc ? ` src ${q.firstSrc}` : ''}`);
  }
}

async function commandFill(flags) {
  const courseSpec = requireFlag(flags, 'course', 'fill');
  const workSpec = requireFlag(flags, 'work', 'fill');
  const answersFile = requireFlag(flags, 'answers', 'fill');
  const expected = questionCount(flags) ?? DEFAULT_QUESTIONS;

  // 校验前置到开浏览器前，坏文件直接报
  const answersPath = resolvePath(answersFile);
  if (!existsSync(answersPath)) fail(ERR.NOT_FOUND, `答案文件不存在：${answersPath}`);
  let answers;
  try {
    answers = validateAnswers(JSON.parse(await readFile(answersPath, 'utf8')));
  } catch (e) {
    if (e instanceof CxError) throw e;
    fail(ERR.BAD_ANSWERS, `答案文件不是合法 JSON：${e.message}`);
  }

  const page = await openPage();
  const { course, clazz, name: courseName } = await resolveCourse(page, courseSpec, flags);
  await openWorkList(page, course, clazz);
  const row = matchSpec(await readWorkRows(page), workSpec);
  await clickWork(page, row, expected);
  const questions = await readQuestions(page);
  if (questions.length !== expected) {
    fail(ERR.BAD_FLAG_VALUE, `页面有 ${questions.length} 个编辑器，期望 ${expected} 个；用 --questions ${questions.length}`);
  }
  if (answers.length > questions.length) {
    fail(ERR.BAD_ANSWERS, `答案有 ${answers.length} 条，作业只有 ${questions.length} 题`);
  }
  step(`作业 ${row.name} 共 ${questions.length} 题，填 ${answers.length} 题`);

  const results = [];
  for (let i = 0; i < answers.length; i += 1) {
    const question = questions[i];
    const applied = await writeAnswer(page, question, answers[i]);
    if (applied.imgs !== applied.uploaded) {
      fail(ERR.INTERNAL, `第 ${question.index} 题插图 ${applied.imgs} 张，上传 ${applied.uploaded} 张`);
    }
    if (applied.htmlLength === 0) fail(ERR.INTERNAL, `第 ${question.index} 题 setContent 后内容为空`);
    results.push({ index: question.index, chars: applied.chars, imgs: applied.imgs, firstSrc: applied.firstSrc });
    step(`#${question.index} 字数 ${applied.chars} 图 ${applied.imgs}`);
  }

  if (flags.submit) {
    step('在同页面提交（无重导航）');
    const after = await submitCurrentPage(page, row, course, clazz);
    if (flags.json) {
      emit('fill', { work: row, answers: results, submitted: true, finalStatus: after.status }, flags);
      return;
    }
    console.log(`已提交 ${after.name}：状态 ${after.status}，截止 ${after.deadline}`);
    return;
  }
  if (flags.json) { emit('fill', { work: row, answers: results, submitted: false }, flags); return; }
  console.log(`已填 ${answers.length} 题，未提交（要提交跑 cx submit 或 fill --submit）`);
}

async function commandSubmit(flags) {
  const courseSpec = requireFlag(flags, 'course', 'submit');
  const workSpec = requireFlag(flags, 'work', 'submit');
  const expected = questionCount(flags) ?? DEFAULT_QUESTIONS;
  const page = await openPage();
  const { course, clazz, name: courseName } = await resolveCourse(page, courseSpec, flags);
  await openWorkList(page, course, clazz);
  const row = matchSpec(await readWorkRows(page), workSpec);
  if (!/做作业|重新编辑/.test(row.action)) {
    fail(ERR.BAD_FLAG_VALUE, `${row.name} 的列表动作是“${row.action}”，不是可编辑状态`);
  }
  await clickWork(page, row, expected);
  const after = await submitCurrentPage(page, row, course, clazz);
  if (flags.json) { emit('submit', { work: row, finalStatus: after.status }, flags); return; }
  console.log(`已提交 ${after.name}：状态 ${after.status}，截止 ${after.deadline}`);
}

async function commandPdf(positional, flags) {
  const objectid = positional[0];
  if (!objectid) fail(ERR.MISSING_FLAG, '缺 <objectid>，用法：' + usageFor('pdf'));
  if (!/^[0-9a-f]{32}$/.test(objectid)) fail(ERR.BAD_FLAG_VALUE, `objectid 不像 32 位十六进制：${objectid}`);
  const base = (flags.base || PDF_BASE).replace(/\/+$/, '');
  const outdir = resolvePath(positional[1] || `pdf-${objectid}`);
  await mkdir(outdir, { recursive: true });
  const removed = await clearOldPages(outdir);
  if (removed > 0) step(`清掉 ${removed} 张旧页（${outdir}）`);
  const files = [];
  for (let n = 1; ; n += 1) {
    const url = `${base}/${objectid}/thumb/${n}.png`;
    const response = await fetch(url);
    if (response.status === 404) break;
    if (!response.ok) fail(ERR.INTERNAL, `HTTP ${response.status}：${url}`);
    const bytes = Buffer.from(await response.arrayBuffer());
    const file = join(outdir, `${String(n).padStart(3, '0')}.png`);
    await writeFile(file, bytes);
    files.push({ file, bytes: bytes.length });
    step(`${file} ${bytes.length} 字节`);
  }
  if (files.length === 0) fail(ERR.NOT_FOUND, `一张都没取到，检查 --base（当前 ${base}）或 objectid`);
  if (flags.json) { emit('pdf', { objectid, outdir, pages: files.length, files }, flags); return; }
  console.log(`共 ${files.length} 页 → ${outdir}`);
}

const MANIFEST = {
  name: 'cx',
  description: '学习通作业命令行（ego-browser 驱动）',
  invocation: 'ego-browser nodejs -e "globalThis.__cxArgs=[<args>]; await import(\'file:///C:/Repos/xuexitong-submit/cx.mjs\')"',
  wrappers: ['cx (bash)', 'cx.ps1 (pwsh)'],
  commands: {
    status: { description: '登录态检查', flags: { boolean: ['json'], value: [] }, browser: true },
    courses: { description: '列已加入课程', flags: { boolean: ['json'], value: [] }, browser: true },
    works: { description: '列课程作业', required: ['course'], flags: { boolean: ['json'], value: ['course'] }, browser: true },
    work: { description: '读作业页题数与现有答案', required: ['course', 'work'], flags: { boolean: ['json'], value: ['course', 'work', 'questions'] }, browser: true },
    fill: { description: '填答案（--submit 同进程直提）', required: ['course', 'work', 'answers'], flags: { boolean: ['submit', 'json'], value: ['course', 'work', 'answers', 'questions'] }, browser: true },
    submit: { description: '独立提交（仅服务端已暂存场景）', required: ['course', 'work'], flags: { boolean: ['json'], value: ['course', 'work', 'questions'] }, browser: true },
    pdf: { description: '按 objectid 拉取课件页图', required: ['positional:objectid'], flags: { boolean: ['json'], value: ['base'] }, browser: false },
    spec: { description: '输出此 manifest', flags: { boolean: ['json'], value: [] }, browser: false },
  },
  courseSpec: 'name 走列表匹配 | id/clazz 直接用 | 裸 id 自动补 clazz',
  workSpec: '名称子串：exact → unique-substring → AMBIGUOUS(candidates)',
  answersSchema: [{ text: '<html-string>', images: ['path-to-image'] }],
  errorCodes: Object.values(ERR),
  exitCodes: { success: 0, usage: 2, runtime: 1 },
};

function commandSpec(flags) {
  if (flags.json) { emit('spec', MANIFEST, flags); return; }
  console.log(JSON.stringify(MANIFEST, null, 2));
}

// ---------- 入口 ----------

async function main(argv) {
  const { command, positional, flags } = parseArgs(argv);
  if (!command) {
    process.stdout.write(USAGE);
    return;
  }
  if (flags.help) {
    process.stdout.write(usageFor(command) ? `${usageFor(command)}\n\n${USAGE}` : USAGE);
    return;
  }
  switch (command) {
    case 'status': await commandStatus(flags); break;
    case 'courses': await commandCourses(flags); break;
    case 'works': await commandWorks(flags); break;
    case 'work': await commandWork(flags); break;
    case 'fill': await commandFill(flags); break;
    case 'submit': await commandSubmit(flags); break;
    case 'pdf': await commandPdf(positional, flags); break;
    case 'spec': commandSpec(flags); break;
    default: fail(ERR.USAGE, `未知命令 ${command}`);
  }
}

// __cxArgs 有才跑；裸 node 只给提示不报错
const args = globalThis.__cxArgs;
const isEgoRun = Array.isArray(args) || typeof args === 'string';
const argv = Array.isArray(args) ? args : typeof args === 'string' ? args.split(/\s+/).filter(Boolean) : process.argv.slice(2);

if (!isEgoRun && argv.length === 0) {
  process.stderr.write('cx.mjs 要跑在 ego-browser 里：\n  ego-browser nodejs -e "globalThis.__cxArgs=[\'--help\']; await import(\'file:///C:/Repos/xuexitong-submit/cx.mjs\')"\n或用 ./cx / cx.ps1 wrapper\n');
  process.exitCode = 1;
} else {
  const command = argv[0] || '';
  try {
    await main(argv);
  } catch (error) {
    // parseArgs 之前 command 可能还没确定，json 判断用 argv 里是否有 --json
    const flags = { json: argv.includes('--json') };
    emitError(command, error, flags);
    process.exitCode = exitCodeFor(error);
  }
}
