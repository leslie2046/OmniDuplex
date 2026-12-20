const reviewPerformance = (() => {
  // Review fixtures follow the clock definitions in webui/performance-metrics.js.
  const stages = [
    { name: 'ASR', kind: 'asr', start: 0, first: 73, end: 73 },
    { name: 'Response Judge', kind: 'judge', start: 73, first: null, end: 109 },
    { name: 'LLM', kind: 'text', start: 119, first: 163, end: 319 },
    { name: 'TTS Talker', kind: 'audio', start: 251, first: 281, end: 1517 },
    { name: 'Code2Wav', kind: 'receive', start: 348, first: 443, end: 1720 },
  ]
  const number = value => Number.isFinite(value) ? String(Math.round(value)) : '—'
  const label = (value, estimate = false) => Number.isFinite(value) ? (estimate ? '≈' : '') + number(value) + ' ms' : '—'
  const elapsed = (from, to) => Number.isFinite(from) && Number.isFinite(to) && to >= from ? to - from : null

  function read(article) {
    const typed = !article.id
    const previous = article.id === 'previous-turn'
    const state = article.dataset.metrics ?? 'available'
    const missing = state === 'unavailable' || typed && state === 'interrupted'
    const speechEnd = typed || missing ? null : 0
    const submitted = missing ? null : typed ? 0 : previous ? 328 : 805
    const turnEnd = speechEnd === null ? null : previous ? 258 : 726
    const firstText = missing ? null : submitted + (typed ? 348 : previous ? 264 : state === 'failed' ? 740 : 92)
    const firstAudio = missing || state === 'interrupted' || article.dataset.channel === '文字' ? null
      : submitted + (typed ? 540 : previous ? 420 : state === 'failed' ? 940 : 399)
    const origin = speechEnd ?? submitted
    const e2eOrigin = typed ? submitted : speechEnd
    const rows = [
      { name: 'TTFT', kind: 'text', from: submitted, to: firstText },
      { name: 'TTFA', kind: 'audio', from: submitted, to: firstAudio },
      { name: 'E2E-TTFT', kind: 'text', from: e2eOrigin, to: firstText, estimated: !typed },
      { name: 'E2E-TTFA', kind: 'audio', from: e2eOrigin, to: firstAudio, estimated: !typed },
    ].map(row => ({
      ...row,
      start: elapsed(origin, row.from),
      end: elapsed(origin, row.to),
      duration: elapsed(row.from, row.to),
    }))
    const aligned = !typed && !missing && submitted >= stages[0].end
    let stageRows = stages
    if (typed) {
      stageRows = stages.slice(2).filter(row => firstAudio !== null || row.kind === 'text')
    } else if (state === 'interrupted') {
      stageRows = [...stages.slice(0, 2), { ...stages[2], end: 180, incomplete: true }]
    }
    const shift = aligned ? submitted - stages[0].end : typed ? -stages[2].start : 0
    const coordinate = value => missing || value === null ? null : value + shift
    const turnRows = turnEnd === null ? [] : [
      { name: '轮次检测等待', kind: 'wait', start: 0, end: turnEnd, duration: turnEnd, estimated: true },
    ]
    const stageData = stageRows.map(row => ({
      ...row, start: coordinate(row.start), first: coordinate(row.first), end: coordinate(row.end),
      duration: missing ? null : elapsed(row.start, row.end),
    }))
    return {
      typed, aligned, missing, rows, stageData, turnRows,
      origin: missing ? '暂无有效时间点' : typed ? '文字提交' : '发声结束（估算）',
    }
  }

  function labels(article) {
    return read(article).rows.map(row => `<span>${row.name} ${label(row.duration, row.estimated)}</span>`).join('')
  }

  function scaleFor(maximum) {
    const target = Math.max(1, maximum / 4)
    const base = 10 ** Math.floor(Math.log10(target))
    return ([1, 2, 2.5, 5, 10].find(step => step * base >= target) ?? 10) * base * 4
  }

  function track(row, scale) {
    const x = time => Math.round(time / scale * 1000)
    function bar(start, end, outline) {
      if (!Number.isFinite(start) || !Number.isFinite(end) || start >= scale) return ''
      return `<rect class="waterfall-bar ${outline ? 'waterfall-wait' : ''}" data-kind="${row.kind}" x="${x(start)}" y="5" width="${Math.max(2, x(Math.min(end, scale)) - x(start))}" height="10" rx="3"/>`
    }
    const guides = [0, 250, 500, 750, 1000].map(point => `<line class="waterfall-gridline" x1="${point}" x2="${point}" y1="0" y2="20"/>`).join('')
    const marker = Number.isFinite(row.first) && row.first <= scale
      ? `<line class="waterfall-marker" x1="${x(row.first)}" x2="${x(row.first)}" y1="2" y2="18"/>` : ''
    const spans = Number.isFinite(row.first)
      ? bar(row.start, row.first, true) + (row.first < row.end ? bar(row.first, row.end, false) : '')
      : bar(row.start, row.end, false)
    return `<svg class="waterfall-track" viewBox="0 0 1000 20" preserveAspectRatio="none" aria-hidden="true">${guides}${spans}${marker}</svg>`
  }

  function waterfall(article, full = false) {
    const data = read(article)
    const groups = [
      ...(data.turnRows.length ? [{ title: '轮次检测 · 客户端', rows: data.turnRows }] : []),
      { title: '模型 Stage · ' + (data.aligned ? 'ASR 锚点对齐（估算）' : '原生请求独立零点'), rows: data.stageData },
      { title: '首包延迟 · ' + data.origin, rows: data.rows },
    ]
    const maximum = Math.max(1, ...groups.flatMap(group => group.rows.map(row => row.end ?? 0)))
    const firstMaximum = Math.max(0, ...data.rows.map(row => row.end ?? 0))
    const fullScale = scaleFor(maximum)
    const scale = full ? fullScale : Math.min(fullScale, Math.max(2000, Math.ceil(firstMaximum / 500) * 500))
    const ticks = Array.from({ length: 5 }, (_, index) => `<span>${scale * index / 4}</span>`).join('')
    const table = groups.map(group => `<div class="waterfall-group" role="heading" aria-level="4">${group.title}</div>` +
      group.rows.map(row => {
        const first = elapsed(row.start, row.first)
        const prefix = row.estimated && row.duration !== null ? '≈' : row.incomplete && row.duration !== null ? '≥' : ''
        const duration = prefix + number(row.duration)
        return `<div class="waterfall-row">
           <span>${row.name}</span>${track(row, scale)}
           <span class="waterfall-number">${number(first)}</span><span class="waterfall-number">${duration}</span>
         </div>`
      }).join('')).join('')
    const zero = data.aligned ? '统一零点 · 发声结束（估算） · ASR 完成事件对齐（含网络误差）' : '统一毫秒刻度 · 服务端与客户端各用独立零点'
    return `<div class="between waterfall-head">
        <h3>性能瀑布图</h3>
        <button type="button" class="waterfall-toggle" data-waterfall-toggle>${full ? '首包视图' : '完整视图'}</button>
      </div>
      <small>${zero}</small>
      <div class="waterfall-table" aria-label="性能瀑布图，单位毫秒">
        <div class="waterfall-row waterfall-axis">
          <span>指标（ms）</span><div class="waterfall-ticks">${ticks}</div>
          <span class="waterfall-number">首输出</span><span class="waterfall-number">耗时</span>
        </div>
        ${table}
      </div>
      <small>${scale < fullScale ? '首包视图截取时间窗口，右侧保留完整观测耗时。' : ''}浅色为等待首输出，实色为后续处理，竖线为首输出。≈ 为估算，≥ 为已观测下限。语音 TTFT / TTFA 从 ASR 完成起算，E2E 从估算发声结束起算。文字从提交起算。缺失数据以 — 表示。</small>`
  }

  return { labels, waterfall }
})()
