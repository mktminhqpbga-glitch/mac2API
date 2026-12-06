// Run with: node tests/test_play_provider_default.cjs
// Pure unit checks against the actual functions embedded in admin.html.
// No browser, HTTP calls, Chrome window or AI usage.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '..', 'admin.html'), 'utf8');
function section(first, last) {
  const start = html.indexOf(first);
  assert(start >= 0, `Missing ${first}`);
  const end = html.indexOf(last, start);
  assert(end > start, `Missing ${last}`);
  return html.slice(start, end);
}
const source = section('function choosePlayModel(', '\nfor (const [kind, id] of Object.entries(playModelFields))')
  + section('function playTaskStorageKey(', '\nasync function pollPlayTask(');
const { choosePlayModel, playTaskStorageKey } = vm.runInNewContext(
  source + '\n({choosePlayModel, playTaskStorageKey})');

const images = ['muse/image', 'gemini-web/image', 'chatgpt/image'];
const texts = ['muse/text', 'gemini-web/text', 'chatgpt/text'];
assert.equal(choosePlayModel('image', images, 'muse/image', '', 'chatgpt', false), 'chatgpt/image');
assert.equal(choosePlayModel('text', texts, 'muse/text', '', 'chatgpt', false), 'chatgpt/text');
assert.equal(choosePlayModel('image', images, 'muse/image', 'chatgpt', '', true), 'chatgpt/image');
assert.equal(choosePlayModel('image', images, 'muse/image', '', 'chatgpt', true), 'muse/image');
assert.equal(choosePlayModel('image', images, 'muse/image', '', '', false), 'muse/image');
assert.equal(choosePlayModel('image', ['muse/image'], 'muse/image', 'chatgpt', '', false), '');
assert.equal(choosePlayModel('image', ['muse/image'], 'muse/image', '', 'chatgpt', false), '');
assert.equal(choosePlayModel('video', ['muse/video'], 'muse/video', '', 'chatgpt', false), 'muse/video');

const legacyMuseTask = 'mac2api.play.media.admin.image';
assert.equal(playTaskStorageKey('admin', 'image', 'muse/image'), legacyMuseTask);
assert.equal(playTaskStorageKey('admin', 'image', 'chatgpt/image'), legacyMuseTask + '.chatgpt%2Fimage');
assert.equal(playTaskStorageKey('admin', 'image', 'gemini-web/image'), legacyMuseTask + '.gemini-web%2Fimage');
assert.notEqual(playTaskStorageKey('admin', 'image', 'chatgpt/image'), legacyMuseTask);
assert.notEqual(playTaskStorageKey('admin', 'image', 'chatgpt/image'),
                playTaskStorageKey('admin', 'image', 'gemini-web/image'));
assert.notEqual(playTaskStorageKey('admin', 'image', 'chatgpt/image'),
                playTaskStorageKey('clientId', 'image', 'chatgpt/image'));

assert(html.includes("api('/admin/chatgpt-codex').catch(() => null)"),
  'The default must be based on the active Codex connection, not the first Muse option.');
assert(html.includes("model:$('playImageModel').value"),
  'Image task must use the model from the image dropdown.');
assert(html.includes("if (activeTab === 'openai') playProvider = 'chatgpt';"),
  'Navigating from ChatGPT should preserve the provider.');
console.log('Thử API model default / per-model task isolation: PASS (offline)');
