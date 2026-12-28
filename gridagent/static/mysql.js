// 由 index.html 的 MySQL 模式调用，沿用相同的 JWT、审核和 Worker 入口。
function taskFacts(task, raw) {
  const fault = {SUSPECTED_MULTI_USER_OUTAGE:'疑似多户停电',SUSPECTED_SINGLE_USER_OUTAGE:'疑似单户停电',
    TRANSIENT_INTERRUPTION:'闪断已恢复',COMMUNICATION_FAILURE:'通信中断',UNKNOWN:'证据不足'};
  const card = document.createElement('div');
  const fields = [
    [task.area_id + ' · ' + task.event_id, task.status],
    ['研判结论',fault[task.diagnosis?.fault_type]],
    ['影响范围',task.diagnosis && task.diagnosis.affected_meters.length + ' 户'],
    ['核查设备',task.topology?.suspected_node],
    ['责任班组',task.topology?.assigned_team],
    ['风险等级',({LOW:'低风险',HIGH:'高风险',UNKNOWN:'待核实'})[task.draft?.risk_level]],
    ['审核依据', task.rule_check?.review_reason?.split(',').map(k =>
      ({important_user:'重要用户',plan_adjustment:'计划调整',complaint:'用户投诉',IMPORT:'批量导入'})[k] || k).join('、')],
    ['处置原因',task.reason],
    ['派单状态',task.dispatch?.status],
    ['模拟回执',task.dispatch?.external_order_id]
  ];
  const grid = document.createElement('div');
  grid.className = 'task-facts';
  for (const [label,value] of fields) {
    if (!value) continue;
    const name = document.createElement('span');
    const val = document.createElement('strong');
    name.textContent = label;
    val.textContent = value;
    grid.append(name,val);
  }
  const fold = document.createElement('details');
  const title = document.createElement('summary');
  title.textContent = '展开完整研判数据与证据编号';
  fold.append(title,raw);
  card.append(grid,fold);
  return card;
}

function focusTree(snap) {
  const targets = new Set(state.request?.meter_ids || []);
  const selected = [...targets].slice(0, 3);
  selected.push(...snap.meters.filter(m => !targets.has(m)).slice(0, 5 - selected.length));
  const parent = new Map(snap.edge_refs.map(([p,c]) => [c,p]));
  const pos = {};
  let level = selected;
  for (let y = 265; y > 0; y -= 76) {
    level.forEach((id, i) => { pos[id] = [(i + 0.5) * 680 / level.length, y]; });
    level = [...new Set(level.map(id => parent.get(id)).filter(Boolean))];
  }
  return pos;
}

function areaActions() {
  const area = state.areas?.find(a => a.area_id === $('area-picker').value);
  const ready = area && area.area_id === state.snapshot?.area_id;
  const existing = ready && area.task_id;
  $('area-start').disabled = !ready || !area.event_id || (!existing && state.actor !== 'U001');
  $('area-start').textContent = existing ? '查看 ' + area.task_id : '开始研判';
  $('area-open').disabled = !ready;
  for (const id of ['btn-submit-task','btn-submit-concurrent','btn-submit-conflict']) {
    $(id).disabled = !ready || !area.event_id;
  }
  if (!ready) return;
  $('area-info').textContent = [area.feeder_id, area.team_id, area.meter_count + ' 户',
    area.event_id ? area.event_id + ' · ' + area.reported_count + ' 条采集告警' : '正常对照 · 无告警',
    area.status || (area.event_id ? '待受理' : ''),
    area.status === 'WAITING_REVIEW' ? '切换 U002 审核' : '',
    area.status === 'QUEUED' ? '请推进 Worker' : ''].filter(Boolean).join('　');
}

async function loadDirectory() {
  const r = await v1('/areas');
  if (!r.ok) {
    state.areas = [];
    $('area-info').textContent = '台区加载失败，请刷新或重新签发 JWT';
    areaActions();
    return;
  }
  const picker = $('area-picker');
  const current = picker.value;
  state.areas = r.body.areas;
  $('dataset-info').textContent = '业务日回放　' + state.areas.length + ' 台区 · ' +
    r.body.meter_count.toLocaleString() + ' 户 · ' + r.body.alarm_count + ' 条采集告警';
  $('live-status').textContent = 'MySQL · ' + r.body.workspace;
  picker.replaceChildren(...state.areas.map(a => new Option(
    [a.area_id, a.area_name, a.event_id || '无告警', a.status || ''].filter(Boolean).join('  '), a.area_id)));
  if (state.areas.some(a => a.area_id === current)) picker.value = current;
  areaActions();
}

async function loadArea(id) {
  state.request = state.snapshot = null;
  $('area-picker').value = id;
  $('snapshot-editor').value = '';
  $('meter-history').hidden = true;
  $('meter-picker').replaceChildren();
  $('area-info').textContent = '正在读取台账与告警…';
  $('area-title').textContent = id + ' · 部分户表供电路径';
  renderTopo();
  areaActions();
  if (!id) return;
  const r = await v1('/areas/' + id);
  if ($('area-picker').value !== id) return;
  if (!r.ok) {
    $('area-info').textContent = '未加载快照 · ' + r.body.code;
    return;
  }
  const {snapshot,request,as_of} = r.body;
  state.snapshot = snapshot;
  state.request = request;
  $('area-clock').textContent = new Date(as_of).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}) + ' 北京时间';
  $('req-event-id').value = request?.event_id || '';
  $('req-source-id').value = request ? 'GROUP-' + request.event_id : '';
  $('req-meters').value = request?.meter_ids.join(',') || '';
  $('req-alarm-type').value = request?.alarm_type || '';
  $('req-idem').value = randIdem();
  $('snapshot-label').textContent = id + ' · 告警和只读快照';
  $('snapshot-editor').value = JSON.stringify({alarms:snapshot.alarms,...snapshot},null,2);
  $('snapshot-editor').scrollTop = 0;
  const hits = new Set(request?.meter_ids || []);
  $('meter-picker').replaceChildren(...snapshot.meters.map(m => new Option(m + (hits.has(m) ? ' · 已上报' : ''),m)));
  if (hits.size) $('meter-picker').value = request.meter_ids[0];
  areaActions();
  renderTopo();
}

async function openAreaTask() {
  const area = state.areas.find(a => a.area_id === state.snapshot?.area_id);
  if (!area?.event_id) return;
  let task = area.task_id;
  if (!task) {
    $('area-start').disabled = true;
    const r = await v1('/alarms/' + area.event_id + '/tasks', {
      method:'POST', headers:{'Idempotency-Key':'console-business-day-' + area.event_id}
    });
    await syncAll();
    if (!r.ok) return toast('请核对受理状态 · ' + r.body.code);
    task = r.body.task_id;
  }
  switchView('tasks');
  await selectTask(task);
}

async function showMeter() {
  const id = $('meter-picker').value;
  if (!id) return;
  const r = await v1('/meters/' + id + '/history');
  if (id !== $('meter-picker').value) return;
  if (!r.ok) return toast('曲线读取失败 · ' + r.body.code);
  const table = document.createElement('table');
  const addRow = values => {
    const row = table.insertRow();
    values.forEach(v => { row.insertCell().textContent = v ?? '—'; });
  };
  addRow(['北京时间','电压 V','电流 A','质量','在线']);
  r.body.readings.forEach(p => addRow([p.local_time.slice(11,16),p.voltage,p.current,p.quality,p.online ? '是' : '否']));
  $('meter-history').replaceChildren(table);
  $('meter-history').hidden = false;
}

async function initMySQL() {
  $('mysql-panel').hidden = $('meter-tools').hidden = false;
  $('btn-reset').style.display = $('btn-save-snap').style.display = 'none';
  $('snapshot-editor').readOnly = true;
  $('scenario-grid').closest('.card').style.display = 'none';
  $('area-picker').onchange = async e => {
    state.selectedTaskId = state.selectedDraft = null;
    state.stream?.abort();
    $('btn-submit-review').disabled = true;
    $('detail-title').textContent = '任务详情';
    $('detail-body').textContent = '请选择任务或从所选台区开始研判。';
    $('detail-summary').style.display = 'none';
    $('detail-timeline').replaceChildren();
    $('review-draft-pill').textContent = '无草稿';
    const area = state.areas.find(a => a.area_id === e.target.value);
    await loadArea(e.target.value);
    if (area?.task_id && area.area_id===state.snapshot?.area_id) await selectTask(area.task_id);
  };
  $('area-open').onclick = () => switchView('workbench');
  $('area-start').onclick = openAreaTask;
  $('meter-open').onclick = showMeter;
  $('meter-picker').onchange = () => { $('meter-history').hidden = true; };
  $('btn-submit-review').disabled = true;
  $('rev-comment').value = '';
  $('rev-comment').placeholder = '请填写核对结果或驳回依据';
  $('quick-normal').textContent = '查看 T001 分支失压告警';
  $('quick-highrisk').textContent = '查看 T002 计划调整告警';
  $('quick-normal').onclick = () => loadArea('T001');
  $('quick-highrisk').onclick = () => loadArea('T002');
  $('quick-step-all').textContent = '连续推进 Worker（最多 5 步）';
  $('quick-ff').textContent = '快进回执重试计时器';
  $('fault-output').textContent = '故障注入仅作用于下一次出队的任务。请先确认队列顺序。';
  VIEW_META.workbench[1] = '选择台区后查看原始报文。受理时核对事件、户表、类型和时间。';
  await loadDirectory();
}
