import { useEffect, useMemo, useState } from 'react'
import { IconClipboardCheck, IconLock, IconSearch } from '@tabler/icons-react'
import { TH, TD, TD_R, TR_HOVER, fmtRub, pnlColor } from '../styles/tokens'

type SpanId = 'train' | 'later' | 'recent' | 'all'
type SideFilter = 'all' | 'long' | 'short'

interface YearRow {
  n: number
  net: number
  wins: number
  win: number
}

interface SpanSummary {
  n: number
  wins: number
  win: number | null
  net: number
  dd: number
  long_n: number
  short_n: number
  years: Record<string, YearRow>
  criterion: boolean
}

interface TradeRow {
  day: string
  side: 'long' | 'short'
  entry_time: string
  exit_time: string
  entry: number
  exit: number
  rub: number
}

interface EquityPoint {
  time: string
  equity: number
  drawdown: number
}

interface PaperCheck {
  paper_only: boolean
  live_trading: boolean
  rule: string
  details?: string[]
  fee: number
  locked_on: string
  criterion: string
  note?: string
  spans: Record<SpanId, SpanSummary>
  equity: EquityPoint[]
  trades: TradeRow[]
}

const SPANS: { id: SpanId; label: string; hint: string }[] = [
  { id: 'train', label: 'Обучение 2020–2024', hint: 'правило выбрано только здесь' },
  { id: 'later', label: '2025–2026', hint: 'этот отрезок уже смотрели раньше' },
  { id: 'recent', label: '19.08–18.12.2026', hint: 'последние месяцы' },
  { id: 'all', label: 'Вся история', hint: '2020–2026' },
]

const PAGE_SIZE = 60

function inSpan(day: string, span: SpanId): boolean {
  if (span === 'train') return day <= '2024-12-31'
  if (span === 'later') return day >= '2025-01-01'
  if (span === 'recent') return day >= '2026-08-19' && day <= '2026-12-18'
  return true
}

function equityOf(trades: TradeRow[]): EquityPoint[] {
  const curve: EquityPoint[] = []
  let total = 0
  let peak = 0
  for (const trade of trades) {
    total += trade.rub
    peak = Math.max(peak, total)
    curve.push({ time: trade.exit_time, equity: total, drawdown: total - peak })
  }
  return curve
}

function EquitySvg({ points }: { points: EquityPoint[] }) {
  const width = 920
  const height = 180
  const pad = 8
  if (points.length < 2) {
    return <div style={{ color: 'var(--t-text-3)', fontSize: 10, padding: 12 }}>Недостаточно сделок для кривой</div>
  }
  const values = points.map(p => p.equity)
  const min = Math.min(0, ...values)
  const max = Math.max(0, ...values)
  const span = max - min || 1
  const x = (i: number) => pad + (i / (points.length - 1)) * (width - pad * 2)
  const y = (v: number) => pad + (1 - (v - min) / span) * (height - pad * 2)
  const line = points.map((p, i) => `${x(i).toFixed(1)},${y(p.equity).toFixed(1)}`).join(' ')
  const zero = y(0)
  const last = points[points.length - 1]
  return (
    <svg viewBox={`0 0 ${width} ${height}`} width="100%" height={height} role="img" aria-label="Кривая капитала">
      <line x1={pad} x2={width - pad} y1={zero} y2={zero} stroke="var(--t-border)" strokeWidth="1" />
      <polyline fill="none" stroke={last.equity >= 0 ? 'var(--t-green)' : 'var(--t-red)'} strokeWidth="1.6" points={line} />
    </svg>
  )
}

function Metric({ label, value, color, sub }: { label: string; value: string; color?: string; sub?: string }) {
  return (
    <div style={{ padding: '8px 10px', background: 'var(--t-elevated)', borderRadius: 4, border: '1px solid var(--t-border)' }}>
      <div style={{ fontSize: 8, color: 'var(--t-text-3)', fontFamily: 'var(--t-font-mono)', fontWeight: 700, letterSpacing: 0.5, marginBottom: 3 }}>{label}</div>
      <div style={{ fontSize: 14, fontWeight: 700, fontFamily: 'var(--t-font-mono)', color: color ?? 'var(--t-text)' }}>{value}</div>
      {sub && <div style={{ fontSize: 8, color: 'var(--t-text-3)', fontFamily: 'var(--t-font-mono)', marginTop: 2 }}>{sub}</div>}
    </div>
  )
}

export default function SiPaperPage() {
  const [data, setData] = useState<PaperCheck | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [span, setSpan] = useState<SpanId>('train')
  const [side, setSide] = useState<SideFilter>('all')
  const [year, setYear] = useState('all')
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(0)

  useEffect(() => {
    let cancelled = false
    fetch('/si-paper-check.json')
      .then(async res => {
        if (!res.ok) throw new Error(`Не удалось загрузить проверку: ${res.status}`)
        return res.json() as Promise<PaperCheck>
      })
      .then(payload => {
        if (!cancelled) setData(payload)
      })
      .catch(err => {
        if (!cancelled) setError(err instanceof Error ? err.message : 'Ошибка загрузки')
      })
    return () => { cancelled = true }
  }, [])

  const spanTrades = useMemo(() => {
    if (!data) return []
    return data.trades.filter(trade => inSpan(trade.day, span))
  }, [data, span])

  const years = useMemo(() => {
    return Array.from(new Set(spanTrades.map(trade => trade.day.slice(0, 4)))).sort()
  }, [spanTrades])

  const filtered = useMemo(() => {
    return spanTrades.filter(trade => {
      if (side !== 'all' && trade.side !== side) return false
      if (year !== 'all' && !trade.day.startsWith(year)) return false
      if (!search) return true
      const q = search.toLowerCase()
      return trade.day.includes(q) || trade.entry_time.toLowerCase().includes(q) || trade.side.includes(q)
    })
  }, [spanTrades, side, year, search])

  const summary = data?.spans[span]
  const curve = useMemo(() => equityOf(spanTrades), [spanTrades])
  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE))
  const pageRows = filtered.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE)

  const changeSpan = (next: SpanId) => {
    setSpan(next)
    setYear('all')
    setPage(0)
  }

  if (error) {
    return (
      <div style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--t-red)', fontFamily: 'var(--t-font-mono)', fontSize: 12 }}>
        {error}
      </div>
    )
  }

  if (!data || !summary) {
    return (
      <div style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--t-text-3)', fontFamily: 'var(--t-font-mono)', fontSize: 11 }}>
        Загрузка бумажной проверки Si…
      </div>
    )
  }

  return (
    <div style={{ height: '100%', overflow: 'auto', background: 'var(--t-bg)', padding: 14 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10, flexWrap: 'wrap' }}>
        <IconClipboardCheck size={14} color="var(--t-accent)" />
        <div style={{ fontFamily: 'var(--t-font-mono)', fontSize: 12, fontWeight: 700, color: 'var(--t-text)' }}>Бумажная проверка Si</div>
        <span style={{ fontSize: 9, color: 'var(--t-amber)', fontFamily: 'var(--t-font-mono)', border: '1px solid var(--t-amber)', borderRadius: 3, padding: '1px 6px' }}>
          ТОЛЬКО БУМАГА
        </span>
        <span style={{ fontSize: 9, color: 'var(--t-red)', fontFamily: 'var(--t-font-mono)', border: '1px solid var(--t-red)', borderRadius: 3, padding: '1px 6px' }}>
          ЖИВАЯ ТОРГОВЛЯ ВЫКЛЮЧЕНА
        </span>
      </div>

      <div style={{ padding: '10px 12px', background: 'var(--t-panel)', border: '1px solid var(--t-border)', borderRadius: 4, marginBottom: 12 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 6 }}>
          <IconLock size={11} color="var(--t-text-3)" />
          <span style={{ fontSize: 9, color: 'var(--t-text-3)', fontFamily: 'var(--t-font-mono)', fontWeight: 700, letterSpacing: 0.6 }}>ЗАКРЕПЛЁННОЕ ПРАВИЛО</span>
        </div>
        <div style={{ fontSize: 12, color: 'var(--t-text)', fontFamily: 'var(--t-font-mono)', marginBottom: 6 }}>{data.rule}</div>
        {data.details?.map(line => (
          <div key={line} style={{ fontSize: 10, color: 'var(--t-text-2)', fontFamily: 'var(--t-font-mono)', lineHeight: 1.5 }}>{line}</div>
        ))}
        <div style={{ fontSize: 10, color: 'var(--t-text-3)', fontFamily: 'var(--t-font-mono)', marginTop: 6 }}>
          Комиссия {data.fee.toFixed(2)} ₽ за круг. Выбор правила: {data.locked_on}. Критерий: {data.criterion}.
        </div>
        {data.note && (
          <div style={{ fontSize: 10, color: 'var(--t-amber)', fontFamily: 'var(--t-font-mono)', marginTop: 6, lineHeight: 1.5 }}>{data.note}</div>
        )}
      </div>

      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 12 }}>
        {SPANS.map(item => {
          const active = span === item.id
          const ok = data.spans[item.id].criterion
          return (
            <button
              key={item.id}
              onClick={() => changeSpan(item.id)}
              style={{
                padding: '6px 10px', borderRadius: 3, cursor: 'pointer',
                border: `1px solid ${active ? 'var(--t-accent)' : 'var(--t-border)'}`,
                background: active ? 'var(--t-accent-soft)' : 'var(--t-elevated)',
                color: active ? 'var(--t-text)' : 'var(--t-text-2)',
                fontFamily: 'var(--t-font-mono)', fontSize: 10, textAlign: 'left',
              }}
            >
              <div>{item.label}</div>
              <div style={{ fontSize: 8, color: ok ? 'var(--t-green)' : 'var(--t-red)', marginTop: 2 }}>
                {ok ? 'критерий выполнен' : 'критерий не выполнен'} · {item.hint}
              </div>
            </button>
          )
        })}
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: 6, marginBottom: 12 }}>
        <Metric label="ЧИСТАЯ ПРИБЫЛЬ" value={fmtRub(summary.net)} color={pnlColor(summary.net)} sub={`${summary.n} сделок`} />
        <Metric label="ПРОСАДКА" value={fmtRub(summary.dd)} color="var(--t-red)" sub={`|просадка| ${Math.abs(summary.dd) < summary.net ? 'меньше прибыли' : 'не меньше прибыли'}`} />
        <Metric label="КРИТЕРИЙ" value={summary.criterion ? 'выполнен' : 'не выполнен'} color={summary.criterion ? 'var(--t-green)' : 'var(--t-red)'} sub="прибыль > 0 и просадка меньше прибыли" />
        <Metric label="ДОЛЯ ПРИБЫЛЬНЫХ" value={summary.win == null ? '—' : `${summary.win.toFixed(1)}%`} sub={`${summary.wins} прибыльных`} />
        <Metric label="ЛОНГ" value={String(summary.long_n)} />
        <Metric label="ШОРТ" value={String(summary.short_n)} />
      </div>

      <div style={{ background: 'var(--t-panel)', border: '1px solid var(--t-border)', borderRadius: 4, padding: '8px 10px', marginBottom: 12 }}>
        <div style={{ fontSize: 9, color: 'var(--t-text-3)', fontFamily: 'var(--t-font-mono)', fontWeight: 700, letterSpacing: 0.6, marginBottom: 4 }}>КРИВАЯ КАПИТАЛА, 1 КОНТРАКТ</div>
        <EquitySvg points={curve} />
      </div>

      <div style={{ background: 'var(--t-panel)', border: '1px solid var(--t-border)', borderRadius: 4, marginBottom: 12, overflow: 'hidden' }}>
        <div style={{ fontSize: 9, color: 'var(--t-text-3)', fontFamily: 'var(--t-font-mono)', fontWeight: 700, letterSpacing: 0.6, padding: '8px 10px' }}>РЕЗУЛЬТАТ ПО ГОДАМ</div>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead>
            <tr>
              <th style={TH}>ГОД</th>
              <th style={{ ...TH, textAlign: 'right' }}>СДЕЛКИ</th>
              <th style={{ ...TH, textAlign: 'right' }}>ПРИБЫЛЬНЫЕ</th>
              <th style={{ ...TH, textAlign: 'right' }}>ЧИСТАЯ</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(summary.years).map(([y, row]) => (
              <tr key={y} style={TR_HOVER}>
                <td style={TD}>{y}</td>
                <td style={TD_R}>{row.n}</td>
                <td style={TD_R}>{row.win.toFixed(1)}%</td>
                <td style={{ ...TD_R, color: pnlColor(row.net) }}>{fmtRub(row.net)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 8, flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, background: 'var(--t-elevated)', border: '1px solid var(--t-border)', borderRadius: 3, padding: '0 8px', height: 26 }}>
          <IconSearch size={11} color="var(--t-text-3)" />
          <input
            value={search}
            onChange={e => { setSearch(e.target.value); setPage(0) }}
            placeholder="Дата или время"
            style={{ background: 'none', border: 'none', outline: 'none', color: 'var(--t-text)', fontFamily: 'var(--t-font-mono)', fontSize: 10, width: 140 }}
          />
        </div>
        {(['all', 'long', 'short'] as SideFilter[]).map(item => (
          <button
            key={item}
            onClick={() => { setSide(item); setPage(0) }}
            style={{
              height: 26, padding: '0 8px', borderRadius: 3, cursor: 'pointer',
              border: `1px solid ${side === item ? 'var(--t-accent)' : 'var(--t-border)'}`,
              background: side === item ? 'var(--t-accent-soft)' : 'var(--t-elevated)',
              color: 'var(--t-text-2)', fontFamily: 'var(--t-font-mono)', fontSize: 10,
            }}
          >
            {item === 'all' ? 'Все стороны' : item === 'long' ? 'Лонг' : 'Шорт'}
          </button>
        ))}
        <select
          value={year}
          onChange={e => { setYear(e.target.value); setPage(0) }}
          style={{ height: 26, background: 'var(--t-elevated)', color: 'var(--t-text)', border: '1px solid var(--t-border)', borderRadius: 3, fontFamily: 'var(--t-font-mono)', fontSize: 10 }}
        >
          <option value="all">Все годы</option>
          {years.map(y => <option key={y} value={y}>{y}</option>)}
        </select>
        <span style={{ marginLeft: 'auto', fontSize: 10, color: 'var(--t-text-3)', fontFamily: 'var(--t-font-mono)' }}>{filtered.length} сделок</span>
      </div>

      <div style={{ background: 'var(--t-panel)', border: '1px solid var(--t-border)', borderRadius: 4, overflow: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead>
            <tr>
              <th style={TH}>ДЕНЬ</th>
              <th style={TH}>СТОРОНА</th>
              <th style={TH}>ВХОД</th>
              <th style={TH}>ВЫХОД</th>
              <th style={{ ...TH, textAlign: 'right' }}>ЦЕНА ВХОДА</th>
              <th style={{ ...TH, textAlign: 'right' }}>ЦЕНА ВЫХОДА</th>
              <th style={{ ...TH, textAlign: 'right' }}>РЕЗУЛЬТАТ</th>
            </tr>
          </thead>
          <tbody>
            {pageRows.map(trade => (
              <tr key={`${trade.entry_time}-${trade.side}`} style={TR_HOVER}>
                <td style={TD}>{trade.day}</td>
                <td style={{ ...TD, color: trade.side === 'long' ? 'var(--t-green)' : 'var(--t-red)' }}>{trade.side === 'long' ? 'лонг' : 'шорт'}</td>
                <td style={TD}>{trade.entry_time}</td>
                <td style={TD}>{trade.exit_time}</td>
                <td style={TD_R}>{trade.entry.toFixed(0)}</td>
                <td style={TD_R}>{trade.exit.toFixed(0)}</td>
                <td style={{ ...TD_R, color: pnlColor(trade.rub) }}>{fmtRub(trade.rub)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 8 }}>
        <button
          disabled={page <= 0}
          onClick={() => setPage(p => Math.max(0, p - 1))}
          style={{ height: 26, padding: '0 10px', borderRadius: 3, border: '1px solid var(--t-border)', background: 'var(--t-elevated)', color: 'var(--t-text-2)', cursor: page <= 0 ? 'default' : 'pointer', fontFamily: 'var(--t-font-mono)', fontSize: 10 }}
        >
          Назад
        </button>
        <span style={{ fontSize: 10, color: 'var(--t-text-3)', fontFamily: 'var(--t-font-mono)', alignSelf: 'center' }}>{page + 1} / {totalPages}</span>
        <button
          disabled={page + 1 >= totalPages}
          onClick={() => setPage(p => Math.min(totalPages - 1, p + 1))}
          style={{ height: 26, padding: '0 10px', borderRadius: 3, border: '1px solid var(--t-border)', background: 'var(--t-elevated)', color: 'var(--t-text-2)', cursor: page + 1 >= totalPages ? 'default' : 'pointer', fontFamily: 'var(--t-font-mono)', fontSize: 10 }}
        >
          Дальше
        </button>
      </div>
    </div>
  )
}
