(() => {
  const directory = $('company-directory');
  const list = $('company-list');
  let companyId = '';
  const history = $('company-mission-history');
  const missionView = $('company-mission-view');
  const missionList = $('company-mission-list');
  const missionSearch = $('company-mission-search');
  const missionStatus = $('company-mission-status');
  const needsReview = $('company-mission-needs-review');
  let revisionId = '';
  let revisionSourceIds;
  let feedbackUpload;
  let signoffTarget;
  let templateSource;
  let templateLaunch;
  const missionTimestamp = new Intl.DateTimeFormat(undefined, {dateStyle: 'medium', timeStyle: 'short'});
  let missionRows = [];
  let selectedMissionId = '';
  let listSignature;
  const taskList = $('company-tasks');
  const detail = $('company-mission-detail');
  let company;
  let generation = 0;
  let polling = false;
  let activePage = 'missions';
  let displayedMission;
  let selectedTaskKey = '';
  let agentEdit;
  const workspace = $('company-workspace');
  const feedback = $('company-message');
  const pageButtons = [...document.querySelectorAll('[data-company-page]')];

  function showPage(page) {
    activePage = page;
    $('company-page-compose').hidden = page !== 'compose';
    for (const button of pageButtons) {
      const selected = button.dataset.companyPage === page;
      $('company-page-' + button.dataset.companyPage).hidden = !selected;
      if (selected || (page === 'compose' && button.dataset.companyPage === 'missions')) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    }
  }

  for (const button of pageButtons) {
    button.onclick = () => navigateTo(companyPagePath(button.dataset.companyPage));
  }

  function options(element, rows, label, placeholder) {
    const selected = element.value;
    const entries = rows.map(row => [row.id, label(row)]);
    const signature = JSON.stringify([placeholder, entries]);
    if (element.dataset.options === signature && element.options.length) return;
    element.dataset.options = signature;
    element.replaceChildren(new Option(placeholder, ''), ...entries.map(([id, text]) => new Option(text, id)));
    if (rows.some(row => row.id === selected)) element.value = selected;
  }

  const url = id => '/companies/' + encodeURIComponent(id);
  const missionPath = (id, missionId) => url(id) + '/missions/' + encodeURIComponent(missionId);
  const briefPath = (id, missionId) => url(id) + '/briefs/' + encodeURIComponent(missionId);

  function companyPagePath(page) {
    if (page === 'missions') return url(companyId);
    if (page === 'compose') return missionPath(companyId, 'new');
    return url(companyId) + '/' + page;
  }

  function navigateTo(path) {
    location.hash = path;
  }

  function resourceLink(label, path) {
    const link = document.createElement('a');
    link.className = 'table-link';
    link.href = '#' + path;
    link.textContent = label;
    return link;
  }

  function showMessage(message) {
    feedback.textContent = message;
    feedback.hidden = !message;
  }

  function showError(error) {
    showMessage(error.message);
  }

  function openDialog(dialog) {
    const error = dialog.querySelector('[role="alert"]');
    error.textContent = '';
    error.hidden = true;
    dialog.showModal();
  }

  for (const button of document.querySelectorAll('[data-open-company-dialog]')) {
    button.onclick = () => openDialog($(button.dataset.openCompanyDialog));
  }
  for (const button of document.querySelectorAll('[data-close-company-dialog]')) {
    button.onclick = () => button.closest('dialog').close();
  }
  $('company-new-mission').onclick = () => navigateTo(companyPagePath('compose'));
  $('company-missions-back').onclick = () => navigateTo(companyPagePath('missions'));
  missionSearch.oninput = renderMissionHistory;
  missionStatus.onchange = renderMissionHistory;
  needsReview.onchange = () => refreshMissions().catch(showError);

  function renderTable(container, columns, rows, empty) {
    if (!rows.length) {
      const message = document.createElement('p');
      message.className = 'muted company-empty';
      message.textContent = empty;
      container.replaceChildren(message);
      return;
    }
    const scroll = document.createElement('div');
    scroll.className = 'company-table';
    const table = document.createElement('table');
    const header = table.createTHead().insertRow();
    for (const title of columns) {
      const cell = document.createElement('th');
      cell.scope = 'col';
      cell.textContent = title;
      header.append(cell);
    }
    const body = table.createTBody();
    for (const row of rows) {
      const tr = body.insertRow();
      const name = document.createElement('th');
      name.scope = 'row';
      name.append(row[0]);
      tr.append(name);
      for (const value of row.slice(1)) tr.insertCell().append(value);
    }
    scroll.append(table);
    container.replaceChildren(scroll);
  }

  function renderOrganization() {
    const departments = [...company.departments];
    const byDepartment = new Map(departments.map(row => [row.id, {name: row.name, count: 0}]));
    const agents = [...company.agents].sort((a, b) => a.definition.name.localeCompare(b.definition.name));
    const agentRows = agents.map(agent => {
      const department = byDepartment.get(agent.department_id);
      if (department) department.count++;
      const edit = document.createElement('button');
      edit.type = 'button';
      edit.className = 'outline';
      edit.textContent = 'Edit agent';
      edit.setAttribute('aria-label', 'Edit agent ' + agent.definition.name);
      edit.onclick = () => {
        const form = $('company-agent-edit');
        const values = {
          department_id: agent.department_id,
          model: agent.definition.model,
          instructions: agent.definition.instructions,
        };
        agentEdit = {companyId, agentId: agent.id, values};
        $('company-agent-edit-name').textContent = agent.definition.name;
        options(form.elements.department_id, departments, row => row.name, 'Select a department');
        for (const [field, value] of Object.entries(values)) form.elements[field].value = value;
        openDialog(form.closest('dialog'));
      };
      return [agent.definition.name, department?.name ?? '—', agent.definition.model, edit];
    });
    renderTable($('company-agents'), ['Agent', 'Department', 'Model', 'Actions'], agentRows, 'No agents yet.');
    renderTable($('company-departments'), ['Department', 'Agents'],
      departments.map(row => [row.name, String(byDepartment.get(row.id).count)]), 'No departments yet.');
    $('company-agent-count').textContent = String(agents.length);
    $('company-department-count').textContent = String(departments.length);
    $('company-add-agent').disabled = !departments.length;
    $('company-agent-empty').hidden = departments.length > 0;
    options($('company-agent').elements.department_id, departments, row => row.name, 'Select a department');
  }

  function updateAgentOptions() {
    for (const element of taskList.querySelectorAll('select')) {
      options(element, company.agents, row => row.definition.name, 'Assign an agent');
    }
    $('company-mission-fields').disabled = company.agents.length === 0;
    $('company-mission-empty').hidden = company.agents.length > 0;
  }

  function addTask(values = {}) {
    if (taskList.children.length >= 12) return;
    const task = document.createElement('details');
    task.open = true;
    task.className = 'company-task';
    task.innerHTML = `<summary>Task</summary>
      <label>Task key<input name="key" required maxlength="40" pattern="[a-z][a-z0-9\\-]{0,39}" placeholder="research"></label>
      <label>Agent<select name="agent_id" required></select></label>
      <label>Instructions<textarea name="instruction" required maxlength="2000" rows="2"></textarea></label>
      <label>Acceptance criteria<textarea name="acceptance" required maxlength="2000" rows="2"></textarea></label>
      <label>Dependencies<input name="dependencies" placeholder="Task keys, comma separated"></label>
      <button type="button" class="text-btn">Remove task</button>`;
    task.querySelector('button').onclick = () => {
      task.remove();
      if (taskList.children.length === 0) addTask();
      $('company-add-task').disabled = false;
    };
    for (const existing of taskList.children) existing.open = false;
    taskList.append(task);
    updateAgentOptions();
    for (const [name, value] of Object.entries(values)) {
      const input = task.querySelector(`[name="${name}"]`);
      if (input) input.value = value;
    }
    const key = task.querySelector('[name="key"]');
    const updateTitle = () => task.querySelector('summary').textContent = key.value || 'Task';
    key.addEventListener('input', updateTitle);
    task.addEventListener('invalid', () => { task.open = true; }, true);
    updateTitle();
    $('company-add-task').disabled = taskList.children.length >= 12;
  }

  async function loadWorkspace({focus = false} = {}) {
    const id = companyId;
    const snapshot = ++generation;
    workspace.hidden = true;
    clearMissionDetail();
    $('company-charter').textContent = '';
    showMessage('');
    if (!id) return;
    let data;
    try {
      data = await api(url(id));
    } catch (error) {
      if (generation !== snapshot) return;
      companyId = '';
      directory.hidden = false;
      await loadCompanies();
      throw error;
    }
    if (generation !== snapshot) return;
    if (company?.id !== id) {
      taskList.replaceChildren();
      $('company-mission').reset();
      missionSearch.value = '';
      missionStatus.value = '';
      needsReview.checked = false;
      clearRevision();
      missionRows = [];
      listSignature = undefined;
    }
    company = data;
    $('company-name').textContent = company.name;
    $('company-charter').innerHTML = richText.render(company.charter);
    renderOrganization();
    if (!taskList.children.length) addTask();
    updateAgentOptions();
    workspace.hidden = false;
    if (focus && !$('view-companies').hidden) $('company-name').focus();
    if (activePage === 'missions') await refreshMissions();
    if (activePage === 'templates') await refreshTemplates();
  }

  function clearMissionDetail() {
    detail.replaceChildren();
    delete detail.dataset.signature;
    displayedMission = null;
    selectedTaskKey = '';
  }

  async function openCompanyPage(id, page, missionId) {
    const previousMission = companyId === id ? selectedMissionId : '';
    companyId = id;
    selectedMissionId = missionId;
    directory.hidden = true;
    $('company-mission-history-back').href = '#' + url(id);
    showPage(page);

    clearMissionDetail();
    if (company?.id !== id || workspace.hidden) {
      await loadWorkspace({focus: true});
      return;
    }

    if (page === 'templates') return refreshTemplates();
    if (page !== 'missions') return;
    await refreshMissions();
    if (companyId !== id || selectedMissionId !== missionId || activePage !== 'missions'
        || $('view-companies').hidden) return;
    if (missionId) {
      $('company-mission-history-back').focus();
    } else if (previousMission) {
      const link = Array.from(missionList.querySelectorAll('a')).find(
        link => link.getAttribute('href') === '#' + missionPath(id, previousMission),
      );
      (link ?? $('company-new-mission')).focus();
    }
  }

  async function loadCompanies() {
    list.setAttribute('aria-busy', 'true');
    try {
      const rows = await api('/companies');
      renderTable(list, ['Company', 'Charter'], rows.map(row => [
        resourceLink(row.name, url(row.id)),
        preview(row.charter.replace(/\s+/g, ' ').trim(), 150),
      ]), 'No companies yet. Create a company to get started.');
    } catch (error) {
      list.textContent = 'Could not load companies.';
      throw error;
    } finally {
      list.removeAttribute('aria-busy');
    }
  }

  function showDirectory() {
    generation++;
    companyId = '';
    selectedMissionId = '';
    workspace.hidden = true;
    directory.hidden = false;
    showMessage('');
    directory.querySelector('h1').focus();
    return loadCompanies();
  }

  function missionTitle(objective) {
    return objective.split(/\r?\n/)[0].replace(/^#{1,6}\s+/, '');
  }

  function renderMissionHistory() {
    const query = missionSearch.value.trim().toLowerCase();
    const status = missionStatus.value;
    const signature = JSON.stringify([missionRows, query, status]);
    if (signature === listSignature) return;
    listSignature = signature;
    const matching = missionRows.filter(row => (!status || row.status === status) &&
      row.objective.toLowerCase().includes(query));
    renderTable(missionList, ['Mission', 'Execution', 'Sign-off', 'Created'], matching.map(row => {
      const title = missionTitle(row.objective) || 'Untitled mission';
      const badge = document.createElement('span');
      badge.className = 'status ' + row.status;
      badge.textContent = row.status;
      return [resourceLink(title, missionPath(companyId, row.id)),
        badge, signoffLabel(row.signoff_status), missionTimestamp.format(new Date(row.created_at))];
    }), missionRows.length ? 'No missions match your filters.' : 'No missions yet.');
  }

  function qualitySummary(label, result) {
    const states = {pending: 'Pending', passed: 'Passed', needs_revision: 'Needs revision',
      repair_pending: 'Repair pending', needs_human_review: 'Needs human review',
      incomplete: 'Incomplete', not_run: 'Not run'};
    return `<p><strong>${label}</strong> · ${states[result.status]}</p>` +
      (result.issues.length ? `<ul>${result.issues.map(issue => `<li>${esc(issue)}</li>`).join('')}</ul>` : '');
  }

  async function refreshMissions() {
    const id = companyId;
    const snapshot = generation;
    const missionId = selectedMissionId;
    history.hidden = Boolean(missionId);
    missionView.hidden = !missionId;
    if (!missionId) {
      const reviewOnly = needsReview.checked;
      const rows = await api(url(id) + '/missions' + (reviewOnly ? '?needs_review=true' : ''));
      if (generation !== snapshot || selectedMissionId || activePage !== 'missions' || needsReview.checked !== reviewOnly) return;
      missionRows = rows;
      renderMissionHistory();
      return;
    }
    if (!detail.hasChildNodes()) detail.textContent = 'Loading mission…';
    const mission = await api(missionPath(id, missionId)).catch(error => {
      if (generation === snapshot && selectedMissionId === missionId) detail.textContent = error.message;
      return null;
    });
    if (!mission) return;
    if (generation !== snapshot || selectedMissionId !== missionId) return;
    displayedMission = mission;
    const signature = JSON.stringify(mission);
    if (detail.dataset.signature === signature && detail.hasChildNodes()) return;
    const focusedTask = document.activeElement?.dataset.missionTask;
    const briefOpen = detail.querySelector('.mission-task-brief')?.open;
    const objectiveOpen = detail.querySelector('.mission-objective')?.open;
    detail.dataset.signature = signature;
    const tasks = mission.tasks;
    if (!tasks.some(task => task.key === selectedTaskKey)) {
      selectedTaskKey = (tasks.find(task => task.error) ||
        tasks.find(task => task.artifact) || tasks[0])?.key || '';
    }
    const completed = mission.tasks.filter(task => task.status === 'completed').length;
    detail.innerHTML = `<h3 class="mission-title">${esc(missionTitle(mission.objective))}</h3>
      <div class="company-actions"><span>Execution <span class="status ${esc(mission.status)}">${esc(mission.status)}</span></span>
        <span class="muted">${completed} of ${mission.tasks.length} tasks completed</span>
        <button type="button" class="outline" data-save-template>Save as template</button>
        ${mission.source_reports ? '' : '<button type="button" class="outline" data-copy-mission>Copy to new mission</button>'}
      </div>
      ${mission.revision_of_id ? `<p><a href="#${esc(missionPath(id, mission.revision_of_id))}">Original mission</a></p>` : ''}
      ${mission.template ? `<p>Template · <a href="#${esc(url(id) + '/templates')}">${esc(mission.template.name)} · Version ${mission.template.version}</a></p>` : ''}
      ${mission.validation ? `<div class="company-brief">
        ${qualitySummary('Validation', mission.validation_result)}
        ${qualitySummary('Review', mission.review_result)}
      </div>` : ''}
      ${signoffPanel(mission, id)}
      ${mission.source_reports ? feedbackEvidence(mission, id) : ''}
      <details class="company-brief mission-objective" ${objectiveOpen ? 'open' : ''}><summary>Mission objective</summary>
        <div class="rich-content">${richText.render(mission.objective)}</div>
      </details>
      <h4 class="mission-tasks-heading">Tasks</h4>
      ${tasks.length ? `<div class="mission-task-layout">
        <div class="inspection-list" role="group" aria-label="Mission tasks">
          ${tasks.map(task => `<button type="button" data-mission-task="${esc(task.key)}" aria-controls="mission-task-detail">
            <strong>${esc(task.key)}</strong><span class="status ${esc(task.status)}">${esc(task.status)}</span>
            <small>${esc(task.agent)}</small>
          </button>`).join('')}
        </div>
        <section id="mission-task-detail" class="inspection-detail" aria-label="Selected task"></section>
      </div>` : '<p class="muted">No tasks recorded.</p>'}`;
    renderSelectedTask(briefOpen);
    if (focusedTask) {
      [...detail.querySelectorAll('[data-mission-task]')].find(button => button.dataset.missionTask === focusedTask)?.focus({preventScroll: true});
    }
  }

  function renderSelectedTask(briefOpen = false) {
    const task = displayedMission?.tasks.find(task => task.key === selectedTaskKey);
    if (!task) return;
    for (const button of detail.querySelectorAll('[data-mission-task]')) {
      button.setAttribute('aria-pressed', String(button.dataset.missionTask === task.key));
    }
    $('mission-task-detail').innerHTML = `<h4>${esc(task.key)}</h4>
      <p class="muted">${esc(task.agent)}${task.depends_on.length ? ' · Depends on ' + esc(task.depends_on.join(', ')) : ''}</p>
      ${task.error ? `<p class="eval-error">${esc(task.error)}</p>` : ''}
      ${task.artifact ? `<h5>Work product</h5><div class="rich-content">${richText.render(task.artifact)}</div>` : '<p class="muted">No work product recorded.</p>'}
      <details class="company-brief mission-task-brief" ${briefOpen ? 'open' : ''}><summary>Task brief</summary>
        <div class="rich-content">${richText.render(task.instruction)}</div><h5>Acceptance criteria</h5><div class="rich-content">${richText.render(task.acceptance)}</div>
      </details>
      ${task.first_run_id ? `<button type="button" class="text-btn" data-run="${esc(task.first_run_id)}">Inspect first attempt ↗</button>` : ''}
      ${task.run_id ? `<button type="button" class="text-btn" data-run="${esc(task.run_id)}">Inspect run ↗</button>` : ''}`;
  }

  function submit(id, handle) {
    $(id).addEventListener('submit', async event => {
      event.preventDefault();
      const form = event.currentTarget;
      const button = event.submitter;
      button.disabled = true;
      const dialog = form.closest('dialog');
      const errorNotice = dialog?.querySelector('[role="alert"]');
      if (errorNotice) errorNotice.hidden = true;
      showMessage('');
      try {
        await handle(form);
      } catch (error) {
        if (errorNotice && dialog.open) {
          errorNotice.textContent = error.message;
          errorNotice.hidden = false;
        } else {
          showError(error);
        }
      } finally {
        button.disabled = false;
      }
    });
  }

  submit('company-create', async form => {
    const row = await api('/companies', json(Object.fromEntries(new FormData(form))));
    form.reset();
    form.closest('dialog').close();
    navigateTo(url(row.id) + '/departments');
  });
  submit('company-department', async form => {
    const id = companyId;
    await api(url(id) + '/departments', json(Object.fromEntries(new FormData(form))));
    if (companyId !== id) return;
    form.reset();
    form.closest('dialog').close();
    await loadWorkspace();
  });
  submit('company-agent', async form => {
    const id = companyId;
    await api(url(id) + '/agents', json(Object.fromEntries(new FormData(form))));
    if (companyId !== id) return;
    form.reset();
    form.closest('dialog').close();
    await loadWorkspace();
  });
  submit('company-agent-edit', async form => {
    const edit = agentEdit;
    const {companyId: editedCompanyId, agentId, values} = edit;
    const body = Object.fromEntries([...new FormData(form)]
      .map(([field, value]) => [field, value.trim()])
      .filter(([field, value]) => value !== values[field]));
    if (!Object.keys(body).length) {
      form.closest('dialog').close();
      return;
    }
    await api(url(editedCompanyId) + '/agents/' + encodeURIComponent(agentId), {...json(body), method: 'PATCH'});
    if (agentEdit === edit) form.closest('dialog').close();
    if (companyId === editedCompanyId) {
      await loadWorkspace();
      showMessage('Agent updated for new missions.');
    }
  });
  submit('company-mission', async form => {
    const id = companyId;
    const tasks = [...taskList.children].map(task => {
      const get = name => task.querySelector(`[name="${name}"]`).value;
      return {
        key: get('key'), agent_id: get('agent_id'), instruction: get('instruction'),
        acceptance: get('acceptance'), depends_on: get('dependencies').split(',').map(value => value.trim()).filter(Boolean),
      };
    });
    const body = {objective: form.elements.objective.value, tasks};
    if (revisionId) body.revision_of_id = revisionId;
    const reference = form.elements.validation_reference.value.trim();
    if (reference) {
      try {
        body.validation = {reference: JSON.parse(reference)};
      } catch {
        throw new Error('Enter the validation reference as a JSON object.');
      }
    }
    if (revisionSourceIds) {
      body.validation = {...body.validation, source_ids: revisionSourceIds};
    }
    const mission = await api(url(id) + '/missions', json(body));
    if (companyId === id) {
      form.reset();
      clearRevision();
      taskList.replaceChildren();
      addTask();
      navigateTo(missionPath(id, mission.id));
    }
  });

  function signoffLabel(status) {
    return ({needs_review: 'Needs review', approved: 'Approved', changes_requested: 'Changes requested'})[status] || '—';
  }

  function signoffPanel(mission, id) {
    if (mission.signoff_status === 'needs_review') {
      return `<section class="company-brief" aria-label="Human sign-off">
        <p><strong>Sign-off</strong> · Needs review</p>
        ${mission.source_reports && !mission.validation?.reference
          ? '<p class="muted">Check the category assignments against the uploaded reports before approving.</p>' : ''}
        <div class="company-actions">
          <button type="button" class="primary" data-signoff="approved">Approve</button>
          <button type="button" class="outline" data-signoff="changes_requested">Request changes</button>
        </div>
      </section>`;
    }
    if (!mission.signoff) return '';
    const row = mission.signoff;
    const revision = missionPath(id, mission.id) + '/revision';
    return `<section class="company-brief" aria-label="Human sign-off">
      <p><strong>Sign-off</strong> · ${signoffLabel(row.decision)}</p>
      <p>${esc(row.reviewer)} · ${esc(missionTimestamp.format(new Date(row.created_at)))}</p>
      ${row.notes ? `<p class="signoff-note">${esc(row.notes)}</p>` : ''}
      ${row.decision === 'approved' && mission.source_reports
        ? `<p><a href="#${esc(briefPath(id, mission.id))}">Open published brief</a></p>` : ''}
      ${row.decision === 'changes_requested' ? `<a href="#${esc(revision)}">Open revision draft</a>` : ''}
    </section>`;
  }

  function clearRevision() {
    revisionId = '';
    revisionSourceIds = undefined;
    $('company-revision').hidden = true;
    $('company-revision').replaceChildren();
  }

  function populateDraft(mission) {
    const form = $('company-mission');
    form.elements.objective.value = mission.objective;
    form.elements.validation_reference.value = mission.validation?.reference
      ? JSON.stringify(mission.validation.reference, null, 2) : '';
    taskList.replaceChildren();
    for (const task of mission.tasks) addTask({...task, dependencies: task.depends_on.join(', ')});
    [...taskList.children].forEach((task, index) => { task.open = index === 0; });
  }

  async function loadRevision(id, missionId) {
    if (revisionId === missionId) return;
    const route = location.hash;
    const mission = await api(missionPath(id, missionId));
    if (route !== location.hash) return;
    if (mission.signoff?.decision !== 'changes_requested') throw new Error('This mission has no request for changes.');
    populateDraft(mission);
    revisionId = missionId;
    revisionSourceIds = mission.validation?.source_ids;
    const notice = $('company-revision');
    const note = document.createElement('p');
    note.className = 'signoff-note';
    note.textContent = mission.signoff.notes;
    notice.replaceChildren(resourceLink('Review feedback from the original mission', missionPath(id, missionId)), note);
    notice.hidden = false;
  }

  async function refreshTemplates() {
    const id = companyId;
    const templatePath = url(id) + '/mission-templates';
    const rows = await api(templatePath);
    if (companyId !== id || activePage !== 'templates') return;
    renderTable($('company-templates'), ['Template', 'Version', 'Created', 'Actions'], rows.map(row => {
      const launch = document.createElement('button');
      launch.type = 'button';
      launch.className = 'outline';
      launch.textContent = 'Launch';
      launch.setAttribute('aria-label', `Launch ${row.name}, version ${row.version}`);
      launch.onclick = () => {
        templateLaunch = {companyId: id, row};
        const form = $('company-template-launch');
        form.reset();
        feedbackUpload = undefined;
        $('company-reference-optional').hidden = true;
        form.elements.reports.disabled = false;
        $('company-feedback-preview').replaceChildren();
        $('company-feedback-upload').hidden = !(row.requires_reports && row.requires_reference);
        for (const [name, required] of [['reports', row.requires_reports], ['reference', row.requires_reference]]) {
          const field = form.elements[name];
          field.required = required;
          field.closest('label').hidden = !required;
        }
        $('company-template-launch-name').textContent = `${row.name} · Version ${row.version}`;
        openDialog(form.closest('dialog'));
      };
      return [row.name, String(row.version), missionTimestamp.format(new Date(row.created_at)), launch];
    }), 'Save a mission as a template to reuse it.');
  }

  submit('company-signoff', async form => {
    const target = signoffTarget;
    const body = {...Object.fromEntries(new FormData(form)), decision: target.decision};
    await api(missionPath(target.companyId, target.missionId) + '/signoff', {...json(body), method: 'PUT'});
    form.closest('dialog').close();
    if (target.companyId !== companyId || target.missionId !== selectedMissionId) return;
    if (target.decision === 'changes_requested') {
      navigateTo(missionPath(companyId, target.missionId) + '/revision');
    } else {
      await refreshMissions();
    }
  });
  submit('company-template-save', async form => {
    const target = templateSource;
    const data = Object.fromEntries(new FormData(form));
    const body = {mission_id: target.missionId, name: data.name, source_reports: data.source_reports.trim() || null};
    await api(url(target.companyId) + '/mission-templates', json(body));
    form.closest('dialog').close();
    if (target.companyId === companyId) navigateTo(companyPagePath('templates'));
  });
  submit('company-template-launch', async form => {
    const {companyId: id, row} = templateLaunch;
    const body = {};
    if (form.elements.feedback_csv.files.length) {
      if (!feedbackUpload?.content) throw new Error('Wait for a valid CSV preview or choose a different file.');
      body.feedback_csv = feedbackUpload.content;
    } else if (row.requires_reports) {
      body.reports = form.elements.reports.value;
    }
    if (row.requires_reference && (!body.feedback_csv || form.elements.reference.value.trim())) {
      try {
        body.validation = {reference: JSON.parse(form.elements.reference.value)};
      } catch {
        throw new Error('Enter the validation reference as a JSON object.');
      }
    }
    const mission = await api(url(id) + '/mission-templates/' + encodeURIComponent(row.id) + '/missions', json(body));
    form.closest('dialog').close();
    if (id === companyId) navigateTo(missionPath(id, mission.id));
  });

  const feedbackField = $('company-template-launch').elements.feedback_csv;
  feedbackField.onchange = async () => {
    const target = {};
    feedbackUpload = target;
    const form = feedbackField.form;
    const display = $('company-feedback-preview');
    const file = feedbackField.files[0];
    for (const field of [form.elements.reports, form.elements.reference]) field.required = !file;
    form.elements.reports.disabled = Boolean(file);
    $('company-reference-optional').hidden = !file;
    display.textContent = file ? 'Reading feedback…' : '';
    if (!file) return;
    const id = templateLaunch.companyId;
    try {
      if (file.size > 131072) throw new Error('The CSV file is too large.');
      const content = await file.text();
      const preview = await api(url(id) + '/feedback-preview', json({feedback_csv: content}));
      if (feedbackUpload !== target || id !== companyId) return;
      target.content = content;
      renderTable(display, ['Report ID', 'Feedback'],
        preview.reports.map(row => [row.report_id, row.feedback]), 'No reports found.');
    } catch (error) {
      if (feedbackUpload === target) display.textContent = error.message;
    }
  };

  function feedbackEvidence(mission, id) {
    const records = mission.source_reports;
    return `<details class="company-brief"><summary>Uploaded reports · ${records.length}</summary>
      <dl>${records.map(row => `<dt><strong>${esc(row.report_id)}</strong></dt>
        <dd class="feedback-text">${esc(row.feedback)}</dd>`).join('')}</dl>
    </details>`;
  }

  async function refreshBriefs(id, missionId, reportId) {
    const route = location.hash;
    const container = $('company-briefs');
    container.textContent = 'Loading published briefs…';
    const endpoint = url(id) + '/published-briefs';
    try {
      if (!missionId) {
        const rows = await api(endpoint);
        if (route !== location.hash) return;
        renderTable(container, ['Brief', 'Published'], rows.map(row => [
          resourceLink(missionTitle(row.objective), briefPath(id, row.id)),
          missionTimestamp.format(new Date(row.published_at)),
        ]), 'Approved briefs from uploaded feedback appear here.');
        return;
      }
      const entry = await api(endpoint + '/' + encodeURIComponent(missionId));
      if (route !== location.hash) return;
      const base = briefPath(id, missionId);
      const selected = entry.evidence.find(row => row.report_id === reportId);
      const evidence = entry.evidence.map(row => `<li><a href="#${esc(base + '/evidence/' + encodeURIComponent(row.report_id))}"
        ${row === selected ? 'aria-current="location"' : ''}>${esc(row.report_id)}</a></li>`).join('');
      container.innerHTML = `<p><a href="#${esc(url(id) + '/briefs')}">All published briefs</a></p>
        <h3>${esc(missionTitle(entry.objective))}</h3>
        <p class="muted">Approved by ${esc(entry.signoff.reviewer)} · ${esc(missionTimestamp.format(new Date(entry.signoff.created_at)))}</p>
        <dl>
          <dt>Recommendation</dt><dd>Compare CSV export failure and timeout rates by report row-count band using export job logs.</dd>
          <dt>Owner</dt><dd>${esc(entry.brief.owner)}</dd>
          <dt>Metric</dt><dd>${esc(entry.brief.metric)}</dd>
        </dl>
        <h4>Evidence</h4>
        <ul>${evidence}</ul>
        ${selected ? `<section class="company-brief"><h4 tabindex="-1" data-evidence-heading>${esc(selected.report_id)}</h4>
          <p class="feedback-text">${esc(selected.feedback)}</p></section>` : ''}
        ${reportId && !selected ? '<p>This report is not cited by the brief.</p>' : ''}
        <p><a href="#${esc(missionPath(id, missionId))}">Open source mission</a></p>`;
      container.querySelector('[data-evidence-heading]')?.focus();
    } catch (error) {
      if (route === location.hash) container.textContent = error.message;
    }
  }

  $('company-add-task').onclick = () => addTask();
  detail.onclick = event => {
    const taskButton = event.target.closest('[data-mission-task]');
    if (taskButton) {
      if (selectedTaskKey !== taskButton.dataset.missionTask) {
        selectedTaskKey = taskButton.dataset.missionTask;
        renderSelectedTask();
      }
      return;
    }
    const signoffButton = event.target.closest('[data-signoff]');
    if (signoffButton && displayedMission) {
      const decision = signoffButton.dataset.signoff;
      signoffTarget = {companyId, missionId: displayedMission.id, decision};
      const form = $('company-signoff');
      form.reset();
      form.elements.notes.required = decision === 'changes_requested';
      $('company-signoff-title').textContent = decision === 'approved' ? 'Approve mission' : 'Request changes';
      openDialog(form.closest('dialog'));
      return;
    }
    if (event.target.closest('[data-save-template]') && displayedMission) {
      templateSource = {companyId, missionId: displayedMission.id};
      const form = $('company-template-save');
      form.reset();
      form.elements.name.value = missionTitle(displayedMission.objective).slice(0, 120);
      const reportBlock = displayedMission.tasks.map(task =>
        task.instruction.match(/^(?:[A-Za-z]+[0-9]+: [^\n]+(?:\n|$)){2,}/m)?.[0].trim()
      ).find(Boolean);
      form.elements.source_reports.value = reportBlock || '';
      form.elements.source_reports.required = Boolean(displayedMission.validation && !displayedMission.source_reports);
      form.elements.source_reports.closest('label').hidden = Boolean(displayedMission.source_reports);
      form.elements.source_reports.closest('label').nextElementSibling.hidden = Boolean(displayedMission.source_reports);
      openDialog(form.closest('dialog'));
      return;
    }
    if (event.target.closest('[data-copy-mission]') && displayedMission) {
      const form = $('company-mission');
      if (form.elements.objective.value.trim() && !window.confirm('Replace the current mission draft?')) return;
      clearRevision();
      populateDraft(displayedMission);
      navigateTo(companyPagePath('compose'));
      return;
    }
    const button = event.target.closest('[data-run]');
    if (!button) return;
    view('playground');
    watchRun(button.dataset.run).catch(showError);
  };
  async function restoreRoute() {
    const path = location.hash.slice(1);
    const workbench = Object.keys(workbenchPaths).find(name => workbenchPaths[name] === path);
    if (workbench) {
      showView(workbench);
      if (workbench === 'evaluations') await refreshEvaluations();
      return;
    }

    showView('companies');
    const briefRoute = path.match(/^\/companies\/([^/]+)\/briefs(?:\/([^/]+)(?:\/evidence\/([^/]+))?)?$/);
    if (briefRoute) {
      const [, id, mission, report] = briefRoute.map(segment => segment && decodeURIComponent(segment));
      await openCompanyPage(id, 'briefs', '');
      if (companyId === id && activePage === 'briefs' && location.hash.slice(1) === path) {
        await refreshBriefs(id, mission, report);
      }
      return;
    }

    const companyRoute = path.match(/^\/companies\/([^/]+)(?:\/(agents|departments|templates)|\/missions(?:\/([^/]+)(\/revision)?)?)?$/);
    if (!companyRoute) {
      await showDirectory();
      return;
    }

    const [, companySegment, section, missionSegment, revision] = companyRoute;
    const id = decodeURIComponent(companySegment);
    const page = section || (missionSegment === 'new' || revision ? 'compose' : 'missions');
    const missionId = page === 'missions' && missionSegment ? decodeURIComponent(missionSegment) : '';
    showMessage('');
    await openCompanyPage(id, page, missionId);
    if (revision && activePage === 'compose' && companyId === id) {
      await loadRevision(id, decodeURIComponent(missionSegment));
    } else if (page === 'compose' && revisionId) {
      clearRevision();
      $('company-mission').reset();
      taskList.replaceChildren();
      addTask();
    }
  }

  window.addEventListener('hashchange', () => restoreRoute().catch(showError));
  restoreRoute().catch(showError);
  setInterval(async () => {
    if (polling || (selectedMissionId && displayedMission && !['queued', 'running'].includes(displayedMission.status)) || activePage !== 'missions' || $('view-companies').hidden || $('company-workspace').hidden || !companyId) return;
    polling = true;
    try {
      await refreshMissions();
    } catch (error) {
      showError(error);
    } finally {
      polling = false;
    }
  }, 1500);
})();
