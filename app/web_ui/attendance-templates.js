const templates = {
  missing_arrival: 'Chybějící příchod',
  missing_departure_after_shift: 'Chybějící odchod po směně',
  missing_departure_previous_day: 'Chybějící odchod z předchozího dne',
};
export function renderSettings({el,button,request},ctx,main) {
  const host = el('section', {class:'attendance-templates'}, el('h2', {}, 'KájovoDocházka'),
    el('p', {}, 'E-mailové notifikace docházky. Uložený text se použije od dalšího odeslání.'));
  const actions = el('div', {class:'actions'});
  const status = el('p', {role:'status'});
  host.append(actions, status);
  async function edit(type, title) {
    status.textContent = 'Načítám…';
    let original;
    try { original = (await request('read'))[type]; if (!original) throw Error(); }
    catch { status.textContent = 'Text se nepodařilo načíst. Zkus to znovu.'; return; }
    if (!host.isConnected || host.querySelector('dialog')) return;
    status.textContent = '';
    const subject = el('input', {type:'text', maxlength:200, required:true, value:original.subject});
    const body = el('textarea', {rows:8, maxlength:10000, required:true}, original.body);
    const feedback = el('p', {role:'status'});
    const save = el('button', {type:'submit', class:'primary'}, 'Uložit');
    const dialog = el('dialog', {'aria-label':title});
    const form = el('form', {}, el('h2', {}, title),
      el('label', {class:'field'}, 'Předmět', subject), el('label', {class:'field'}, 'Text e-mailu', body),
      feedback, el('div', {class:'actions'}, button('Zavřít', () => dialog.close()), save));
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (save.disabled) return;
      if (!subject.value.trim() || !body.value.trim()) {
        feedback.textContent = 'Vyplň předmět i text e-mailu.'; return;
      }
      const payload = {type, subject:subject.value, body:body.value, revision:original.revision};
      save.disabled = subject.readOnly = body.readOnly = true;
      feedback.textContent = 'Ukládám…';
      try { await request('save', payload); } catch { /* Read back before another edit. */ }
      try {
        const latest = (await request('read'))[type];
        if (latest.subject === payload.subject && latest.body === payload.body) {
          status.textContent = title + ' – uloženo.';
          dialog.close();
        } else if (latest.revision !== original.revision) {
          feedback.textContent = 'Text mezitím změnil jiný správce. Zkopíruj si úpravy a otevři aktuální znění.';
        } else {
          feedback.textContent = 'Změnu se nepodařilo uložit.';
          save.disabled = subject.readOnly = body.readOnly = false;
        }
      } catch { feedback.textContent = 'Uložení nelze ověřit. Před další úpravou otevři text znovu.'; }
    });
    dialog.addEventListener('close', () => dialog.remove(), {once:true});
    dialog.append(form);
    host.append(dialog);
    dialog.showModal();
  }
  for (const [type,title] of Object.entries(templates)) actions.append(button(title, () => edit(type,title)));
  main.append(host);
}
