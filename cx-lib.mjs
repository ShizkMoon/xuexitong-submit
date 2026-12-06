// cx-lib.mjs：纯函数层，node 可直接测试（不依赖 ego SDK）。
// 所有命令共享的解析、校验、输出、错误码都在这里。

export const ERR = {
  USAGE: 'USAGE',
  UNKNOWN_FLAG: 'UNKNOWN_FLAG',
  MISSING_FLAG: 'MISSING_FLAG',
  BAD_FLAG_VALUE: 'BAD_FLAG_VALUE',
  NOT_FOUND: 'NOT_FOUND',
  AMBIGUOUS: 'AMBIGUOUS',
  NOT_LOGGED_IN: 'NOT_LOGGED_IN',
  TIMEOUT: 'TIMEOUT',
  EMPTY_SUBMIT: 'EMPTY_SUBMIT',
  BAD_ANSWERS: 'BAD_ANSWERS',
  INTERNAL: 'INTERNAL',
};

// 每种命令的 flag 白名单。boolean 不带值，value 要带值。
const COMMAND_FLAGS = {
  status: { boolean: ['json', 'help'], value: [] },
  courses: { boolean: ['json', 'help'], value: [] },
  works: { boolean: ['json', 'help'], value: ['course'] },
  work: { boolean: ['json', 'help'], value: ['course', 'work', 'questions'] },
  fill: { boolean: ['submit', 'json', 'help'], value: ['course', 'work', 'answers', 'questions'] },
  submit: { boolean: ['json', 'help'], value: ['course', 'work', 'questions'] },
  help: { boolean: [], value: [] },
  pdf: { boolean: ['json', 'help'], value: ['base'] },
  spec: { boolean: ['json', 'help'], value: [] },
};

export class CxError extends Error {
  constructor(code, message, extra = {}) {
    super(message);
    this.code = code;
    this.extra = extra;
  }
}

export function fail(code, message, extra) {
  throw new CxError(code, message, extra);
}

const EXIT_BY_CODE = {
  [ERR.USAGE]: 2,
  [ERR.UNKNOWN_FLAG]: 2,
  [ERR.MISSING_FLAG]: 2,
  [ERR.BAD_FLAG_VALUE]: 2,
  [ERR.AMBIGUOUS]: 2,
  [ERR.EMPTY_SUBMIT]: 2,
};

export function exitCodeFor(err) {
  if (!(err instanceof CxError)) return 1;
  return EXIT_BY_CODE[err.code] ?? 1;
}

export function usageFor(command) {
  const map = {
    status: 'status [--json]',
    courses: 'courses [--json]',
    works: 'works --course <名称|id|id/clazz> [--json]',
    work: 'work --course <spec> --work <名称|子串> [--questions N] [--json]',
    fill: 'fill --course <spec> --work <名称|子串> --answers <answers.json> [--questions N] [--submit] [--json]',
    submit: 'submit --course <spec> --work <名称|子串> [--questions N] [--json]',
    pdf: 'pdf <objectid> [outdir] [--base <url前缀>] [--json]',
    spec: 'spec [--json]',
  };
  return map[command] ? `cx ${map[command]}` : '';
}

// 把 argv 解析成 { command, positional, flags }。
// 只收该命令白名单里的 flag；未知 flag / 缺值 / 布尔带值 / 空值都报错。
export function parseArgs(argv) {
  const positional = [];
  const flags = {};
  const command = argv[0];
  if (!command || command === '--help' || command === '-h' || command === 'help') {
    return { command: null, positional: [], flags: { help: true } };
  }
  if (!COMMAND_FLAGS[command]) {
    fail(ERR.USAGE, `未知命令 ${command}，跑 cx --help 看用法`);
  }
  const { boolean: boolSet, value: valueSet } = COMMAND_FLAGS[command];
  const boolLookup = new Set(boolSet);
  const valueLookup = new Set(valueSet);

  for (let i = 1; i < argv.length; i += 1) {
    const token = argv[i];
    if (!token.startsWith('--')) {
      positional.push(token);
      continue;
    }
    const eq = token.indexOf('=');
    const name = eq > 0 ? token.slice(2, eq) : token.slice(2);
    if (boolLookup.has(name)) {
      if (eq > 0) fail(ERR.BAD_FLAG_VALUE, `参数 --${name} 是开关，不带值`);
      flags[name] = true;
      continue;
    }
    if (!valueLookup.has(name)) {
      fail(ERR.UNKNOWN_FLAG, `未知参数 ${token}，跑 cx ${command} --help 看用法`);
    }
    let value;
    if (eq > 0) {
      value = token.slice(eq + 1);
    } else {
      value = argv[i + 1];
      if (value === undefined || value.startsWith('--')) {
        fail(ERR.MISSING_FLAG, `参数 ${token} 缺少值`);
      }
      i += 1;
    }
    if (value === '') fail(ERR.BAD_FLAG_VALUE, `参数 --${name} 的值为空`);
    flags[name] = value;
  }
  return { command, positional, flags };
}

// 名称匹配：exact → unique substring → ambiguity。
// 返回命中的那一条；歧义/未命中都抛 CxError（带 candidates）。
export function matchSpec(rows, needle, label = '作业') {
  const exact = rows.find((r) => r.name === needle);
  if (exact) return exact;
  const matches = rows.filter((r) => r.name.includes(needle));
  if (matches.length === 0) {
    fail(ERR.NOT_FOUND, `没有名称含“${needle}”的${label}。现有：${rows.map((r) => r.name).join('、')}`);
  }
  if (matches.length > 1) {
    const list = matches.map((r) =>
      r.clazzId ? `${r.name}(${r.courseId}/${r.clazzId})` : r.name,
    );
    fail(ERR.AMBIGUOUS, `“${needle}”匹配多个${label}：${list.join('、')}。用 --course <courseId>/<clazzId> 精确指定`, {
      candidates: matches.map((r) => r.clazzId ? `${r.courseId}/${r.clazzId}` : r.name),
    });
  }
  return matches[0];
}

// --course 的三种形态：
//   '面向对象'         名称，经课程列表解析
//   '266584861/155231850'  显式 id/clazz
//   '266584861'        裸 id，拉列表补 clazz（补不到提示跑 courses）
export function courseSpecIsIdPair(spec) {
  return /^\d+\/\d+$/.test(spec);
}
export function courseSpecIsId(spec) {
  return /^\d+$/.test(spec);
}
export function parseCoursePair(spec) {
  const [course, clazz] = spec.split('/');
  return { course, clazz };
}

export function requireFlag(flags, name, command) {
  if (!flags[name]) {
    fail(ERR.MISSING_FLAG, `缺 --${name}，用法：${usageFor(command)}`);
  }
  return flags[name];
}

export function questionCount(flags) {
  if (flags.questions === undefined) return null;
  const value = Number(flags.questions);
  if (!Number.isInteger(value) || value < 1) {
    fail(ERR.BAD_FLAG_VALUE, `--questions 必须是正整数，收到“${flags.questions}”`);
  }
  return value;
}

// 答案文件 shape 校验（在读文件之前做，能报的错在开浏览器前就报）。
export function validateAnswers(data) {
  if (!Array.isArray(data) || data.length === 0) {
    fail(ERR.BAD_ANSWERS, '答案文件必须是非空数组：' + JSON.stringify(data).slice(0, 200));
  }
  for (let i = 0; i < data.length; i += 1) {
    const item = data[i];
    if (!item || typeof item !== 'object') {
      fail(ERR.BAD_ANSWERS, `第 ${i + 1} 项不是对象`);
    }
    const hasText = typeof item.text === 'string' && item.text.trim();
    const hasImages = Array.isArray(item.images) && item.images.length > 0;
    if (!hasText && !hasImages) {
      fail(ERR.BAD_ANSWERS, `第 ${i + 1} 项既没有 text 也没有 images`);
    }
    if (hasImages) {
      for (const img of item.images) {
        if (typeof img !== 'string' || !img) {
          fail(ERR.BAD_ANSWERS, `第 ${i + 1} 项的 images 里有非字符串路径`);
        }
      }
    }
  }
  return data;
}

// JSON 输出包络。human 模式走 console.log，json 模式走 stdout。
export function envelope(command, data) {
  return { ok: true, command, data };
}
export function errorEnvelope(command, err) {
  const body = {
    ok: false,
    command,
    error: {
      code: err.code || ERR.INTERNAL,
      message: err.message,
      ...(err.extra?.candidates ? { candidates: err.extra.candidates } : {}),
    },
  };
  return body;
}
export function emit(command, data, flags) {
  if (flags.json) {
    process.stdout.write(JSON.stringify(envelope(command, data), null, 2) + '\n');
    return;
  }
  // human 渲染由各命令自己负责（表格、步骤行）
  return null;
}
export function emitError(command, err, flags) {
  if (flags.json) {
    process.stdout.write(JSON.stringify(errorEnvelope(command, err), null, 2) + '\n');
  } else {
    console.error(`错误：${err.message}`);
  }
}

// CJK 宽度感知表格
export function displayWidth(text) {
  let width = 0;
  for (const ch of String(text)) {
    width += ch.codePointAt(0) >= 0x2e80 ? 2 : 1;
  }
  return width;
}
export function pad(text, width) {
  return String(text) + ' '.repeat(Math.max(0, width - displayWidth(text)));
}
export function renderTable(rows, columns) {
  const widths = columns.map((c) =>
    Math.max(displayWidth(c.title), ...rows.map((r) => displayWidth(r[c.key] ?? ''))),
  );
  const line = (cells) => cells.map((cell, i) => pad(cell, widths[i])).join(' | ').trimEnd();
  const head = line(columns.map((c) => c.title));
  const sep = columns.map((_, i) => '-'.repeat(widths[i])).join('-+-');
  const body = rows.map((row) => line(columns.map((c) => row[c.key] ?? '')));
  return [head, sep, ...body].join('\n');
}

// human 模式下的步骤行
export function step(msg) {
  console.error(`→ ${msg}`);
}
