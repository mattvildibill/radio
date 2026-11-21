import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {canonicalSelection, describeRoster} from '../site/assets/host-studio.js';
const catalog = JSON.parse(readFileSync(new URL('../site/assets/host-catalog.json', import.meta.url)));

test('the original pair and independently selected voices have stable identities', () => {
  assert.deepEqual(describeRoster(catalog,catalog.default).map(x=>[x.name,x.voice]), [['Mara','gleam'],['Eli','vesper']]);
  const pair = [{persona:'skeptic',voice:'gleam',extra:'discard'}, {persona:'tester',voice:'gleam'}];
  const roster = describeRoster(catalog,canonicalSelection(catalog,pair));
  assert.deepEqual(roster.map(x=>[x.name,x.voice]), [['Kit','gleam'],['Riley','gleam']]);
  assert.equal(roster[0].extra, undefined);
  assert.equal(catalog.voices.length, 6);
  assert.equal(catalog.personas.length, 6);
});

test('roster preferences cannot restore duplicate, malformed or removed IDs', () => {
  for (const pair of [null, [], [null,{}], [{persona:'eli',voice:'gleam'},{persona:'eli',voice:'vesper'}],
    [{persona:'skeptic',voice:'obsolete'}, {persona:'tester',voice:'vesper'}]]) {
    assert.equal(canonicalSelection(catalog,pair), null);
  }
});

test('picker mounts, saves independent choices, validates duplicate hosts, locks, and restores defaults', async () => {
  const {mountHostStudio, ROSTER_KEY} = await import('../site/assets/host-studio.js');
  const fields = Object.fromEntries(['persona-0','persona-1','voice-0','voice-1','cast-description-0','cast-description-1','host-choice-error','reset-hosts']
    .map(id => [id, {replaceChildren(...options) { this.options=options; }, setCustomValidity(message) { this.invalid=message; }}]));
  const oldOption = globalThis.Option;
  globalThis.Option = class { constructor(label,value) { Object.assign(this, {label,value}); } };
  try {
    const stored = new Map(), rendered = [], fieldset = {
      querySelector: selector => fields[selector.slice(1)],
      addEventListener(type, callback) { assert.equal(type,'change'); this.change=callback; },
    };
    const picker = await mountHostStudio(fieldset, {fetchCatalog:async()=>catalog,
      storage:()=>({getItem:key=>stored.get(key),setItem:(key,value)=>stored.set(key,value)}),onRoster:roster=>rendered.push(roster)});
    assert.equal(fields['voice-0'].options.length, 6);
    assert.deepEqual(picker.selection(), catalog.default);
    fields['persona-0'].value='skeptic'; fields['voice-1'].value='quartz'; fieldset.change();
    assert.deepEqual(JSON.parse(stored.get(ROSTER_KEY)), picker.selection());
    assert.deepEqual(rendered.at(-1).map(host=>[host.name,host.voice]), [['Kit','gleam'],['Eli','quartz']]);
    fields['persona-1'].value='skeptic'; fieldset.change();
    assert.equal(picker.selection(), null);
    assert.match(fields['persona-1'].invalid,/different hosts/);
    picker.setLocked(true); assert.equal(fieldset.disabled,true);
    picker.setLocked(false); assert.equal(fieldset.disabled,false);
    fields['reset-hosts'].onclick();
    assert.deepEqual(picker.selection(),catalog.default);
    assert.equal(fields['persona-1'].invalid,'');
  } finally { globalThis.Option=oldOption; }
});
