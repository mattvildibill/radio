export const ROSTER_KEY = 'radio-host-studio-v1';

export function canonicalSelection(catalog, selection) {
  const valid = Array.isArray(selection) && selection.length === 2 && selection.every(slot =>
    slot && catalog.personas.some(p => p.id === slot.persona) && catalog.voices.some(v => v.id === slot.voice));
  if (!valid || selection[0].persona === selection[1].persona) return null;
  return selection.map(({persona, voice}) => ({persona, voice}));
}

export function describeRoster(catalog, selection) {
  return selection.map(({persona, voice}) => {
    const profile = catalog.personas.find(p => p.id === persona);
    return {persona, voice, name:profile.name, style:profile.label};
  });
}

export async function mountHostStudio(fieldset, {fetchCatalog, storage, onRoster}) {
  const catalog = await fetchCatalog();
  const selects = [0, 1].map(index => ({
    persona: fieldset.querySelector('#persona-' + index), voice: fieldset.querySelector('#voice-' + index),
    description: fieldset.querySelector('#cast-description-' + index),
  }));
  for (const slot of selects) {
    slot.persona.replaceChildren(...catalog.personas.map(p => new Option(p.name + (['mara','eli'].includes(p.id) ? ' · Original' : ' · ' + p.label), p.id)));
    slot.voice.replaceChildren(...catalog.voices.map(v => new Option(v.label + ' · ' + v.description, v.id)));
  }
  function current() {
    return selects.map(slot => ({persona:slot.persona.value, voice:slot.voice.value}));
  }
  function render(save = true) {
    const selection = current(), valid = canonicalSelection(catalog, selection);
    const message = valid ? '' : 'Choose two different hosts. Voice choices are independent.';
    fieldset.querySelector('#host-choice-error').textContent = message;
    selects[1].persona.setCustomValidity(message);
    selects.forEach((slot, i) => {
      const persona = catalog.personas.find(p => p.id === selection[i].persona);
      slot.description.textContent = persona?.style || '';
    });
    if (!valid) return;
    if (save) { try { storage().setItem(ROSTER_KEY, JSON.stringify(valid)); } catch { /* Selection still works in this tab. */ } }
    onRoster(describeRoster(catalog, valid));
  }
  function set(selection, save = true) {
    for (let i = 0; i < selects.length; i++) {
      selects[i].persona.value = selection[i].persona;
      selects[i].voice.value = selection[i].voice;
    }
    render(save);
  }
  let saved;
  try { saved = JSON.parse(storage().getItem(ROSTER_KEY)); } catch { /* Use the familiar cast. */ }
  set(canonicalSelection(catalog, saved) || catalog.default, false);
  fieldset.addEventListener('change', () => render());
  fieldset.querySelector('#reset-hosts').onclick = () => set(catalog.default);
  return {selection: () => canonicalSelection(catalog, current()), setLocked: locked => { fieldset.disabled = locked; }};
}
