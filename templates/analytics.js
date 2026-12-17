const $ = id => document.getElementById(id)
const num = n => n.toLocaleString('ru-RU', {maximumFractionDigits: 2})
const clock = row => new Date(row.started).toLocaleTimeString('ru-RU')
const total = row => row.request_tokens + row.response_tokens
const escapeHTML = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
const labels = {forbidden:'Доступ запрещён', ok:'Успешно', disabled:'Сервер отключён или не найден', tool_error:'Ошибка инструмента', connection_error:'Ошибка соединения'}
let calls = [], page = 0, selected = null
const size = 10

function metrics(rows) {
    const sum = key => rows.reduce((acc, r) => acc + r[key], 0)
    const errors = rows.filter(r => r.status !== 'ok').length
    const input = sum('request_tokens'), output = sum('response_tokens')
    const reported = rows.filter(r => r.model_input !== null).length
    const values = [
        [num(rows.length), 'Инструментов · ' + new Set(rows.map(r => r.tool)).size],
        [num(input + output), num(input) + ' запрос · ' + num(output) + ' ответ'],
        [rows.length ? num(sum('duration') / rows.length) + ' мс' : '—', 'От запроса до завершения'],
        [num(errors), rows.length ? num(errors / rows.length * 100) + '% от всех вызовов' : 'Нет вызовов']
    ]
    document.querySelectorAll('.stats section').forEach((card, i) => {
        card.querySelector('strong').textContent = values[i][0]
        card.querySelector('small').textContent = values[i][1]
    })
    $('usage').textContent = reported
        ? 'Модель · вход ' + num(sum('model_input')) + ' · выход ' + num(sum('model_output')) + ' · данные для ' + reported + ' из ' + rows.length + ' вызовов'
        : ''
    const grouped = new Map()
    for (const r of rows) {
        const item = grouped.get(r.tool) || {tokens:0, count:0}
        item.tokens += total(r)
        item.count++
        grouped.set(r.tool, item)
    }
    $('ranking').innerHTML = [...grouped].sort((a,b) => b[1].tokens-a[1].tokens).map(([name,item]) => {
        const share = item.tokens / (input + output) * 100
        return `<div class="item"><code>${escapeHTML(name)}</code><small>×${item.count}</small>
            <b class="push">${num(item.tokens)}</b><small>${num(share)}%</small></div>
            <div class="track"><i style="width:${share}%"></i></div>`
    }).join('') || '<div class="empty">Нет данных за период</div>'
}

function chart(rows) {
    const recent = rows.slice(0,32).reverse()
    const max = Math.max(1,...recent.map(total))
    $('plot').replaceChildren()
    for (const r of recent) {
        const bar = document.createElement('button')
        bar.title = clock(r) + ' · ' + r.tool + ' · запрос ' + r.request_tokens + ' · ответ ' + r.response_tokens
        bar.setAttribute('aria-label',bar.title)
        bar.innerHTML = `<i style="height:${100*r.response_tokens/max}%"></i><i style="height:${100*r.request_tokens/max}%"></i>`
        bar.onclick = () => {
            page = Math.floor(rows.indexOf(r)/size)
            selectCall(r)
        }
        $('plot').append(bar)
    }
    if (!recent.length) $('plot').innerHTML = '<div class="empty">Здесь появятся вызовы инструментов через /mcp</div>'
    $('axis').innerHTML = recent.length ? `${clock(recent[0])}<span class="push">Последние вызовы · ${recent.length} · макс. ${num(max)}</span><span class="push">${clock(recent.at(-1))}</span>` : ''
}

function details(r) {
    if (!r) {
        $('detail').innerHTML = '<div class="empty">Нет выбранного вызова</div>'
        return
    }
    const stages = []
    if (r.connected !== null) stages.push(['Подключение',0,r.connected])
    if (r.connected !== null) stages.push(['Вызов инструмента',r.connected,r.received ?? r.duration])
    if (r.received !== null) stages.push(['Завершение',r.received,r.duration])
    if (!stages.length) stages.push([r.status === 'disabled' ? 'Проверка доступа' : 'Подключение',0,r.duration])
    const scale = 100 / Math.max(.01,r.duration)
    $('detail').innerHTML = `<div class="item"><code>${escapeHTML(r.tool)}</code></div>
        <p class="muted">Агент · ${escapeHTML(r.agent || 'Нет данных')}</p>
        <p class="muted">Сессия · ${escapeHTML(r.session_tag || 'Нет данных')}</p>
        <small>${new Date(r.started).toLocaleString('ru-RU')}</small>
        <p class="${r.status === 'ok' ? 'good' : 'bad'}">${labels[r.status]}</p><hr>
        <div class="item"><b>Этапы вызова</b><b>${num(r.duration)} мс</b></div>
        ${stages.map(([label,start,end],i) => `<div class="item muted">${label}<span>${num(end-start)} мс</span></div>
            <div class="track"><i style="margin-left:${start*scale}%;width:${(end-start)*scale}%;background:${i===1?'var(--blue)':'var(--mint)'}"></i></div>`).join('')}
        <hr><div class="item">Токены MCP ≈ <b>${num(total(r))}</b></div>
        <div class="item muted">Запрос / ответ <span>${r.request_tokens} / ${r.response_tokens}</span></div>
        <div class="item muted">Модель · вход / выход <span>${r.model_input === null ? 'Нет данных' : r.model_input+' / '+r.model_output}</span></div>
        <details><summary>Метаданные JSON</summary><pre>${escapeHTML(JSON.stringify(r,null,2))}</pre></details>`
}

function selectCall(r) {
    selected = r.id
    render()
    if (innerWidth <= 1050) document.querySelector('aside').scrollIntoView({behavior:'smooth'})
}

function render() {
    const since = +$('period').value ? Date.now() - 3600000 * $('period').value : 0
    const query = $('search').value.trim().toLowerCase()
    const status = $('status').value
    const rows = calls.filter(r => r.started >= since &&
        (!status || (r.status === 'ok') === (status === 'ok')) &&
        (r.tool.toLowerCase().includes(query) || r.id.includes(query) || (r.session_tag || '').includes(query) || (r.agent || '').toLowerCase().includes(query)))
    metrics(rows)
    chart(rows)
    page = Math.min(page, Math.max(0,Math.ceil(rows.length/size)-1))
    const visible = rows.slice(page*size,(page+1)*size)
    const active = visible.find(r => r.id === selected) || visible[0]
    details(active)
    const body = document.querySelector('tbody')
    body.replaceChildren()
    for (const r of visible) {
        const tr = body.insertRow()
        tr.tabIndex = 0
        if (r === active) tr.className = 'selected'
        tr.onclick = () => selectCall(r)
        tr.onkeydown = e => { if(e.key === 'Enter') selectCall(r) }
        const ok = r.status === 'ok'
        tr.innerHTML = `<td class="muted">${clock(r)}</td><td><code>${escapeHTML(r.tool)}</code></td>
            <td class="dot ${ok?'good':'bad'}">${ok?'Успешно':'Ошибка'}</td>
            <td>${num(r.duration)}</td><td>${num(r.request_tokens)}</td><td>${num(r.response_tokens)}</td>`
    }
    $('count').textContent = rows.length ? (page*size+1)+'–'+(page*size+visible.length)+' из '+rows.length : 'Нет вызовов'
    $('prev').disabled = page === 0
    $('next').disabled = (page+1)*size >= rows.length
}

$('prev').onclick = () => { page--; render() }
$('next').onclick = () => { page++; render() }
for (const id of ['period','search','status']) {
    $(id).oninput = () => { page = 0; selected = null; render() }
}
async function refresh() {
    $('refresh').disabled = true
    try {
        const response = await fetch('/api/calls',{cache:'no-store'})
        if (response.status === 401) return location.assign('/login')
        if (!response.ok) throw Error()
        const data = await response.json()
        calls = data.calls
        $('notice').textContent = data.limited ? 'Показаны последние 5 000 вызовов' : ''
        $('update').textContent = 'Обновлено в ' + new Date().toLocaleTimeString('ru-RU')
        render()
    } catch {
        $('notice').textContent = 'Не удалось обновить журнал'
    } finally {
        $('refresh').disabled = false
    }
}
$('refresh').onclick = refresh
refresh()
