// tests/cx-lib.test.mjs
import { test, describe } from 'node:test';
import assert from 'node:assert/strict';
import {
  ERR, CxError, parseArgs, matchSpec,
  courseSpecIsIdPair, courseSpecIsId, parseCoursePair,
  validateAnswers, envelope, errorEnvelope, exitCodeFor, questionCount,
} from '../cx-lib.mjs';

const workRows = [
  { name: '实验6' },
  { name: '实验6(补交)' },
  { name: '实验7' },
  { name: '实验8' },
];

describe('parseArgs', () => {
  test('未知 flag 报 UNKNOWN_FLAG', () => {
    assert.throws(() => parseArgs(['works', '--course', 'x', '--wrok', 'y']), (e) => e.code === ERR.UNKNOWN_FLAG);
  });
  test('缺值报 MISSING_FLAG', () => {
    assert.throws(() => parseArgs(['works', '--course']), (e) => e.code === ERR.MISSING_FLAG);
  });
  test('布尔带值报 BAD_FLAG_VALUE', () => {
    assert.throws(() => parseArgs(['fill', '--submit=1']), (e) => e.code === ERR.BAD_FLAG_VALUE);
  });
  test('--course= 空值报 BAD_FLAG_VALUE', () => {
    assert.throws(() => parseArgs(['works', '--course=']), (e) => e.code === ERR.BAD_FLAG_VALUE);
  });
  test('未知命令报 USAGE', () => {
    assert.throws(() => parseArgs(['frob']), (e) => e.code === ERR.USAGE);
  });
  test('--help 拦截', () => {
    const { command, flags } = parseArgs(['--help']);
    assert.equal(command, null);
    assert.equal(flags.help, true);
  });
  test('questions 是合法 flag', () => {
    const { flags } = parseArgs(['work', '--course', 'x', '--work', 'y', '--questions', '5']);
    assert.equal(flags.questions, '5');
  });
});

describe('matchSpec', () => {
  test('exact 优先于子串', () => {
    const hit = matchSpec(workRows, '实验6');
    assert.equal(hit.name, '实验6');  // 不是'实验6(补交)'
  });
  test('unique substring 命中', () => {
    const hit = matchSpec(workRows, '实验7');
    assert.equal(hit.name, '实验7');
  });
  test('ambiguous 报 AMBIGUOUS 并带 candidates', () => {
    assert.throws(() => matchSpec(workRows, '实验'), (e) => {
      return e.code === ERR.AMBIGUOUS && e.extra.candidates.length === 4;
    });
  });
  test('miss 报 NOT_FOUND', () => {
    assert.throws(() => matchSpec(workRows, '实验9'), (e) => e.code === ERR.NOT_FOUND);
  });
});

describe('courseSpec', () => {
  test('id/clazz 识别', () => {
    assert.equal(courseSpecIsIdPair('266584861/155231850'), true);
    assert.deepEqual(parseCoursePair('266584861/155231850'), { course: '266584861', clazz: '155231850' });
  });
  test('裸 id 识别', () => {
    assert.equal(courseSpecIsId('266584861'), true);
    assert.equal(courseSpecIsId('面向对象'), false);
  });
});

describe('validateAnswers', () => {
  test('空数组报 BAD_ANSWERS', () => {
    assert.throws(() => validateAnswers([]), (e) => e.code === ERR.BAD_ANSWERS);
  });
  test('非对象报 BAD_ANSWERS 带下标', () => {
    assert.throws(() => validateAnswers(['x']), (e) => e.code === ERR.BAD_ANSWERS && e.message.includes('第 1 项'));
  });
  test('无 text/images 报 BAD_ANSWERS', () => {
    assert.throws(() => validateAnswers([{ text: '', images: [] }]), (e) => e.code === ERR.BAD_ANSWERS);
  });
  test('images 非字符串路径报 BAD_ANSWERS', () => {
    assert.throws(() => validateAnswers([{ images: [123] }]), (e) => e.code === ERR.BAD_ANSWERS);
  });
  test('合法答案通过', () => {
    const data = [{ text: '<p>答</p>', images: ['a.jpg'] }];
    assert.equal(validateAnswers(data), data);
  });
});

describe('envelope', () => {
  test('ok 包络', () => {
    const e = envelope('works', { rows: [] });
    assert.deepEqual(e, { ok: true, command: 'works', data: { rows: [] } });
  });
  test('error 包络带 candidates', () => {
    const e = errorEnvelope('work', new CxError(ERR.AMBIGUOUS, 'x', { candidates: ['a', 'b'] }));
    assert.equal(e.ok, false);
    assert.equal(e.error.code, ERR.AMBIGUOUS);
    assert.deepEqual(e.error.candidates, ['a', 'b']);
  });
  test('exitCodeFor', () => {
    assert.equal(exitCodeFor(new CxError(ERR.UNKNOWN_FLAG, 'x')), 2);
    assert.equal(exitCodeFor(new CxError(ERR.NOT_LOGGED_IN, 'x')), 1);
    assert.equal(exitCodeFor(new Error('x')), 1);
  });
});

describe('questionCount', () => {
  test('默认 null', () => assert.equal(questionCount({}), null));
  test('非法值报错', () => {
    assert.throws(() => questionCount({ questions: 'x' }), (e) => e.code === ERR.BAD_FLAG_VALUE);
    assert.throws(() => questionCount({ questions: '0' }), (e) => e.code === ERR.BAD_FLAG_VALUE);
  });
  test('合法值', () => assert.equal(questionCount({ questions: '5' }), 5));
});
