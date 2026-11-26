<template>
  <section
    class="coverage-panel"
    data-testid="coverage-review"
    data-coverage-panel="ticket"
    aria-label="采样窗口覆盖核准与签发"
  >
    <header class="cov-head">
      <div>
        <h3>采样窗口覆盖核准 · 覆盖签发单</h3>
        <p class="cov-desc">
          每窗理论 <strong>{{ detail?.expected_points ?? 4 }}</strong> 点，覆盖门槛
          <strong>{{ thresholdPercent }}%</strong>（至少 {{ requiredPoints }} 个有效位置）；
          重复送达只占一个位置，真实的 0 也计一个有效位置。达标窗口才能核准发送并签出聚合值。
        </p>
      </div>
      <div class="cov-head-actions">
        <button class="btn ghost" type="button" data-testid="reset-coverage" @click="resetScenario">
          重置题设场景
        </button>
        <button class="btn" type="button" data-testid="reload-coverage" @click="reload">
          刷新
        </button>
      </div>
    </header>

    <div v-if="!detail" class="cov-loading" data-testid="coverage-loading">
      覆盖签发单读取中…
    </div>

    <template v-else>
      <div class="ticket-bar" data-testid="coverage-ticket" :data-ticket-id="detail.ticket_id">
        <span class="ticket-no">
          覆盖签发单：<strong data-testid="coverage-ticket-code">{{ detail.ticket_id }}</strong>
        </span>
        <span class="ticket-status" data-testid="coverage-ticket-status">状态：{{ detail.status }}</span>
        <span class="ticket-task">降采样任务 {{ (detail as any).downsample_task }} → 聚合分发 {{ (detail as any).aggregate_task }}</span>
        <span class="ticket-topic">出站 Topic：{{ (detail as any).output_topic }}</span>
      </div>

      <p v-if="notice" class="cov-notice" role="status" data-testid="coverage-notice">{{ notice }}</p>
      <p v-if="errorMessage" class="cov-error" role="alert" data-testid="coverage-error">{{ errorMessage }}</p>

      <div
        v-if="conflict"
        class="conflict-box"
        role="alert"
        data-testid="conflict-alert"
        data-conflict-code="batch_conflict"
      >
        <strong>组包批次冲突（409）：</strong>
        <span data-testid="conflict-message">{{ conflict.message }}</span>
        <ul class="conflict-list">
          <li v-for="stale in conflict.stale_windows ?? []" :key="stale.window_id"
              :data-testid="`conflict-window-${stale.window_id}`">
            {{ stale.window_id }}：{{ (stale.reasons || []).join('；') }}
          </li>
        </ul>
        <button class="btn primary" type="button" data-testid="refresh-continue-W2"
                @click="refreshAndContinue">
          刷新为最新批次，并在原单 {{ detail.ticket_id }} 继续办理第二窗
        </button>
      </div>

      <div class="window-grid">
        <article
          v-for="w in detail.windows"
          :key="w.window_id"
          class="window-card"
          :class="{ qualified: w.qualified, blocked: !w.qualified, dispatched: w.dispatched }"
          :data-testid="`coverage-window-${w.window_id}`"
          :data-window-id="w.window_id"
          :data-window-code="w.code"
          :data-valid-points="w.valid_points"
          :data-expected-points="w.expected_points"
          :data-coverage="w.coverage"
          :data-qualified="w.qualified"
        >
          <header class="window-head">
            <label class="window-pick">
              <input
                type="checkbox"
                :data-testid="`window-select-${w.window_id}`"
                :aria-label="`选择${w.name}`"
                v-model="selected[w.window_id]"
                :disabled="!w.qualified || busy"
              />
              <span class="window-title">{{ w.name }}（{{ w.code }} / {{ w.window_id }}）</span>
            </label>
            <span
              class="coverage-badge"
              :class="w.qualified ? 'ok' : 'low'"
              :data-testid="`coverage-badge-${w.window_id}`"
            >
              {{ w.qualified ? '达到门槛 · 可签发' : '低于门槛 · 不能签出聚合值' }}
            </span>
          </header>

          <div class="coverage-line" :data-testid="`coverage-ratio-${w.window_id}`">
            <span>有效位置 <strong :data-testid="`valid-points-${w.window_id}`">{{ w.valid_points }}/{{ w.expected_points }}</strong></span>
            <span>覆盖率 <strong :data-testid="`coverage-percent-${w.window_id}`">{{ w.coverage_percent }}%</strong></span>
            <span class="token" :data-testid="`batch-token-${w.window_id}`">批次 {{ w.batch_token }}</span>
            <span v-if="w.dispatched" class="sent-tag" :data-testid="`dispatched-tag-${w.window_id}`">当前批次已发出</span>
          </div>

          <div class="positions" :data-testid="`positions-${w.window_id}`">
            <span
              v-for="p in positionSlots(w)"
              :key="p.position"
              class="position-chip"
              :class="{ occupied: p.occupied, missing: !p.occupied, duplicate: p.duplicate }"
              :data-testid="`position-${w.window_id}-${p.position}`"
              :data-occupied="p.occupied"
            >
              <em>P{{ p.position }}</em>
              <template v-if="p.occupied">
                <strong class="pv">{{ formatValue(p.value) }}</strong>
                <small v-if="p.duplicate" class="dup" :data-testid="`duplicate-${w.window_id}-${p.position}`">
                  重复×{{ p.deliveries }}（占1位）
                </small>
              </template>
              <template v-else>
                <strong class="miss">缺失</strong>
              </template>
            </span>
          </div>

          <p class="samples-line" :data-testid="`samples-${w.window_id}`">
            参与样本（去重后）：
            <span v-for="(v, i) in w.values" :key="i" class="sample-value">
              <code>{{ formatValue(v) }}</code><span v-if="i < w.values.length - 1">、</span>
            </span>
            <span v-if="!w.values.length" class="muted">暂无</span>
            <span v-if="hasZero(w)" class="zero-hint" :data-testid="`zero-hint-${w.window_id}`">
              （其中 0 是真实样本，计 1 个有效位置）
            </span>
          </p>

          <p class="aggregate-line" :data-testid="`aggregate-${w.window_id}`">
            聚合值（{{ w.agg_function }}）=
            <strong :data-testid="`aggregate-value-${w.window_id}`">{{ formatValue(w.aggregate_value) }}</strong>
            <span class="muted">
              （sum {{ formatValue(w.aggregates.sum) }} / max {{ formatValue(w.aggregates.max) }}
              / min {{ formatValue(w.aggregates.min) }} / count {{ w.aggregates.count }}）
            </span>
          </p>

          <div class="missing-box" :data-testid="`missing-positions-${w.window_id}`">
            <span class="missing-label">缺失位置：</span>
            <template v-if="w.missing_positions.length">
              <span
                v-for="pos in w.missing_positions"
                :key="pos"
                class="missing-item"
                :data-testid="`missing-position-${w.window_id}-${pos}`"
              >
                第{{ pos }}位置（P{{ pos }}）缺失
              </span>
            </template>
            <span v-else :data-testid="`no-missing-${w.window_id}`">无缺失位置</span>
          </div>

          <div
            v-for="pos in w.missing_positions"
            :key="`fill-${pos}`"
            class="fill-row"
            :data-testid="`fill-row-${w.window_id}-${pos}`"
          >
            <label :for="`fill-${w.window_id}-${pos}`">补齐 P{{ pos }}</label>
            <input
              :id="`fill-${w.window_id}-${pos}`"
              :data-testid="`fill-input-${w.window_id}-${pos}`"
              v-model="fillValues[`${w.window_id}:${pos}`]"
              placeholder="输入样本值，0 也有效"
            />
            <button
              class="btn"
              type="button"
              :data-testid="`fill-submit-${w.window_id}-${pos}`"
              :disabled="busy"
              @click="fillPosition(w.window_id, pos)"
            >
              补齐样本
            </button>
          </div>

          <div v-if="w.window_id === 'W2'" class="late-row">
            <button
              class="btn"
              type="button"
              data-testid="late-sample-W2"
              :disabled="busy"
              @click="lateThenConflict"
            >
              模拟审批期间第二窗第三点迟到，并按页面旧批次组包
            </button>
            <button
              class="btn ghost"
              type="button"
              data-testid="add-late-sample-W2"
              :disabled="busy"
              @click="addLateOnly"
            >
              仅送达第三点（迟到样本）
            </button>
          </div>
        </article>
      </div>

      <div class="approve-bar">
        <button
          class="btn primary big"
          type="button"
          data-testid="approve-send"
          :disabled="busy || selectedCount === 0"
          @click="approveSend"
        >
          {{ busy ? '办理中…' : '核准发送' }}
        </button>
        <span class="muted" data-testid="selected-count">
          已选 {{ selectedCount }} 个达标窗口；低于 75% 的窗口无法勾选，补齐到达标后可在原单继续核准。
        </span>
      </div>

      <section class="dispatch-section" data-testid="dispatch-section">
        <h4>聚合分发实际出站记录（消费覆盖签发单，同批可回查）</h4>
        <p v-if="!dispatches.length" class="muted" data-testid="dispatch-empty">
          本轮尚无真正发出的窗口。
        </p>
        <div
          v-for="d in dispatches"
          :key="d.dispatch_id"
          class="dispatch-card"
          :data-testid="`dispatch-row-${d.dispatch_id}`"
          :data-dispatch-id="d.dispatch_id"
          :data-issuance-id="d.issuance_id"
        >
          <div class="dispatch-head">
            <strong :data-testid="`dispatch-id-${d.dispatch_id}`">{{ d.dispatch_id }}</strong>
            <span>消费签发单 {{ d.ticket_id }} / {{ d.issuance_id }}</span>
            <span>批次 {{ d.batch_token }}</span>
            <span>摘要 {{ d.digest }}</span>
            <span class="ok-tag" :data-testid="`same-batch-${d.dispatch_id}`">
              同批可回查：{{ d.same_batch ? '是' : '否' }}
            </span>
            <button class="link" type="button"
                    :data-testid="`verify-${d.dispatch_id}`"
                    @click="verify(d.dispatch_id)">回查批次</button>
          </div>
          <ul class="dispatch-windows">
            <li
              v-for="dw in d.windows"
              :key="dw.window_id"
              :data-testid="`dispatch-window-${d.dispatch_id}-${dw.window_id}`"
              :data-valid-points="dw.valid_points"
            >
              {{ dw.name }}（{{ dw.window_id }}）：有效点数
              <strong :data-testid="`dispatch-valid-points-${dw.window_id}`">{{ dw.valid_points }}</strong>
              ，样本数 <strong>{{ dw.sample_count }}</strong>
              ，实际发出值
              <code
                class="sent-values"
                :data-testid="`dispatch-values-${dw.window_id}`"
              >[{{ (dw.values || []).map(formatValue).join(', ') }}]</code>
              ，聚合值 {{ formatValue(dw.aggregate_value) }}
            </li>
          </ul>
          <p class="dispatch-total" :data-testid="`dispatch-total-${d.dispatch_id}`">
            本包窗口数 {{ d.window_count }}，样本总数 {{ d.sample_count }}
            （与签发页样本数同批一致，不拼接确认前后的两轮样本）
          </p>
          <pre v-if="verifyMap[d.dispatch_id]" class="verify-box"
               :data-testid="`verify-result-${d.dispatch_id}`">{{ JSON.stringify(verifyMap[d.dispatch_id], null, 2) }}</pre>
        </div>
      </section>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'

import {
  ACTIVE_TICKET,
  addWindowSample,
  approveTicket,
  arriveLateSample,
  bumpCoverage,
  coverageTick,
  fetchDispatches,
  fetchTicket,
  packageWith,
  resetCoverage,
  verifyDispatch,
  type Dispatch,
  type TicketDetail,
  type WindowView,
} from '@/api/coverage'

const detail = ref<TicketDetail | null>(null)
const dispatches = ref<Dispatch[]>([])
const selected = ref<Record<string, boolean>>({})
const fillValues = ref<Record<string, string>>({})
const verifyMap = ref<Record<string, unknown>>({})
const conflict = ref<Record<string, any> | null>(null)
const errorMessage = ref('')
const notice = ref('')
const busy = ref(false)

const thresholdPercent = computed(() =>
  Math.round(Number(detail.value?.coverage_threshold ?? 0.75) * 100))
const requiredPoints = computed(() =>
  Math.ceil(Number(detail.value?.expected_points ?? 4) *
    Number(detail.value?.coverage_threshold ?? 0.75) - 1e-9))
const selectedCount = computed(() =>
  Object.values(selected.value).filter(Boolean).length)

watch(coverageTick, () => {
  void reload()
})

onMounted(() => {
  void reload()
})

function formatValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'number' && Number.isInteger(value)) return String(value)
  if (typeof value === 'number') return String(Math.round(value * 10000) / 10000)
  return String(value)
}

function hasZero(w: WindowView): boolean {
  return (w.values || []).some((v) => v === 0)
}

function positionSlots(w: WindowView): Array<{
  position: number
  occupied: boolean
  value?: number | string | null
  duplicate: boolean
  deliveries: number
}> {
  const byPos = new Map<number, WindowView['samples'][number]>()
  for (const s of w.samples || []) byPos.set(Number(s.position), s)
  const total = w.expected_points || 4
  const slots = []
  for (let p = 1; p <= total; p += 1) {
    const s = byPos.get(p)
    slots.push({
      position: p,
      occupied: Boolean(s),
      value: s?.value ?? null,
      duplicate: Boolean(s?.duplicate),
      deliveries: Number(s?.deliveries ?? (s ? 1 : 0)),
    })
  }
  return slots
}

function applyDefaultSelection(ticket: TicketDetail) {
  const next: Record<string, boolean> = {}
  for (const w of ticket.windows || []) {
    next[w.window_id] = Boolean(w.qualified && !w.dispatched)
  }
  selected.value = next
}

async function reload() {
  errorMessage.value = ''
  try {
    const [ticket, page] = await Promise.all([
      fetchTicket(ACTIVE_TICKET),
      fetchDispatches(),
    ])
    detail.value = ticket
    dispatches.value = page.items || []
    applyDefaultSelection(ticket)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '覆盖签发单读取失败'
  }
}

function chosenSelections(): Array<Record<string, unknown>> {
  if (!detail.value) return []
  return detail.value.windows
    .filter((w) => selected.value[w.window_id])
    .map((w) => ({
      window_id: w.window_id,
      batch_token: w.batch_token,
      expected_revision: w.revision,
      sample_count: w.valid_points,
    }))
}

async function approveSend() {
  busy.value = true
  errorMessage.value = ''
  conflict.value = null
  notice.value = ''
  try {
    const selections = chosenSelections()
    if (!selections.length) {
      errorMessage.value = '请先勾选至少一个达到覆盖要求的窗口'
      return
    }
    const result = await approveTicket(selections, true)
    if (result.status === 409 || result.body.conflict) {
      conflict.value = result.body
      if (result.body.current_ticket) {
        detail.value = result.body.current_ticket as TicketDetail
        applyDefaultSelection(detail.value)
      }
      return
    }
    if (!result.body.ok) {
      errorMessage.value = String(result.body.message || '核准发送被拒绝')
      return
    }
    notice.value = String(result.body.message || '已核准发送')
    bumpCoverage()
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '核准发送失败'
  } finally {
    busy.value = false
  }
}

function parseInput(raw: string): number | string | null {
  const text = raw.trim()
  if (text === '') return null
  if (/^-?\d+$/.test(text)) return Number(text)
  if (/^-?\d*\.\d+$/.test(text)) return Number(text)
  return text
}

async function fillPosition(windowId: string, position: number) {
  const key = `${windowId}:${position}`
  const value = parseInput(fillValues.value[key] ?? '')
  if (value === null) {
    errorMessage.value = '请输入样本值；注意真实的 0 也是有效样本'
    return
  }
  busy.value = true
  errorMessage.value = ''
  try {
    const result = await addWindowSample(windowId, position, value)
    if (!result.body.ok) {
      errorMessage.value = String(result.body.message || '补齐失败')
      return
    }
    fillValues.value[key] = ''
    notice.value = String(result.body.message || '已补齐')
    bumpCoverage()
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '补齐样本失败'
  } finally {
    busy.value = false
  }
}

/**
 * 题设竞态：先记录页面当前批次，再让第二窗第三点迟到，
 * 随后用确认前的旧批次组包 —— 服务端必须 409，且不产生出站记录。
 */
async function lateThenConflict() {
  busy.value = true
  errorMessage.value = ''
  conflict.value = null
  try {
    const w2Before = detail.value?.windows.find((w) => w.window_id === 'W2')
    const staleToken = w2Before?.batch_token ?? 'W2:r1'
    const staleCount = w2Before?.valid_points ?? 2

    const late = await arriveLateSample()
    if (!late.body.ok) {
      errorMessage.value = String(late.body.message || '迟到样本录入失败')
      return
    }
    notice.value = '第二窗第三个有效样本在审批期间迟到，服务端批次已更新；现在用页面确认前的旧批次发起组包…'

    const pkg = await packageWith([
      { window_id: 'W2', batch_token: staleToken, sample_count: staleCount },
    ])
    if (pkg.status === 409 || pkg.body.conflict) {
      conflict.value = pkg.body
      if (pkg.body.current_ticket) {
        detail.value = pkg.body.current_ticket as TicketDetail
        applyDefaultSelection(detail.value)
      }
      const page = await fetchDispatches()
      dispatches.value = page.items || []
    } else if (pkg.body.ok) {
      // 若页面批次本来就是最新的（例如已刷新过），组包直接成功。
      notice.value = String(pkg.body.message || '批次有效，已组包发出')
      bumpCoverage()
      await reload()
    } else {
      errorMessage.value = String(pkg.body.message || '组包被拒绝')
      await reload()
    }
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '迟到样本/组包验证失败'
  } finally {
    busy.value = false
  }
}

async function addLateOnly() {
  busy.value = true
  try {
    const result = await arriveLateSample()
    if (!result.body.ok) {
      errorMessage.value = String(result.body.message || '迟到样本录入失败')
      return
    }
    notice.value = String(result.body.message || '迟到样本已送达')
    bumpCoverage()
    await reload()
  } finally {
    busy.value = false
  }
}

async function refreshAndContinue() {
  conflict.value = null
  notice.value = '已刷新为最新批次，第二窗达标后可直接勾选并在原单继续核准发送。'
  await reload()
  if (detail.value) {
    const w2 = detail.value.windows.find((w) => w.window_id === 'W2')
    if (w2?.qualified) selected.value.W2 = true
  }
}

async function verify(dispatchId: string) {
  try {
    const result = await verifyDispatch(dispatchId)
    verifyMap.value[dispatchId] = result.body
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '批次回查失败'
  }
}

async function resetScenario() {
  busy.value = true
  try {
    await resetCoverage()
    conflict.value = null
    notice.value = '场景已重置：第一窗 0/4/8（0 重复一次），第二窗两点。'
    verifyMap.value = {}
    bumpCoverage()
    await reload()
  } finally {
    busy.value = false
  }
}

defineExpose({ reload })
</script>

<style scoped>
.coverage-panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px;
  margin: 12px 0 18px;
}
.cov-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; }
.cov-head h3 { margin: 0 0 6px; font-size: 16px; }
.cov-desc { color: var(--muted); font-size: 13px; margin: 0; max-width: 820px; line-height: 1.6; }
.cov-head-actions { display: flex; gap: 8px; flex-shrink: 0; }
.cov-loading { padding: 24px; color: var(--muted); }
.ticket-bar {
  display: flex; flex-wrap: wrap; gap: 16px; align-items: center;
  background: #f8fafc; border: 1px dashed var(--border);
  border-radius: 8px; padding: 8px 12px; margin: 12px 0; font-size: 13px;
}
.ticket-no strong { font-size: 15px; }
.ticket-status { color: var(--brand); }
.cov-notice { background: #ecfdf3; border: 1px solid #abefc6; color: #067647;
  padding: 8px 12px; border-radius: 6px; font-size: 13px; }
.cov-error { background: #fef3f2; border: 1px solid #fda29b; color: #b42318;
  padding: 8px 12px; border-radius: 6px; font-size: 13px; }
.conflict-box { background: #fffaeb; border: 1px solid #fedf89; color: #93370d;
  padding: 10px 12px; border-radius: 8px; margin: 10px 0; font-size: 13px; }
.conflict-list { margin: 6px 0; padding-left: 18px; }
.window-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 12px; }
.window-card { border: 1px solid var(--border); border-radius: 10px; padding: 12px; background: #fff; }
.window-card.qualified { border-left: 4px solid #12b76a; }
.window-card.blocked { border-left: 4px solid #f04438; }
.window-card.dispatched { background: #f6fef9; }
.window-head { display: flex; justify-content: space-between; gap: 8px; align-items: center; }
.window-pick { display: flex; align-items: center; gap: 8px; cursor: pointer; }
.window-title { font-weight: 600; font-size: 14px; }
.coverage-badge { font-size: 12px; padding: 2px 8px; border-radius: 999px; white-space: nowrap; }
.coverage-badge.ok { background: #d1fadf; color: #067647; }
.coverage-badge.low { background: #fee4e2; color: #b42318; }
.coverage-line { display: flex; flex-wrap: wrap; gap: 14px; margin: 10px 0; font-size: 13px; }
.coverage-line strong { font-size: 15px; }
.token { color: var(--muted); font-family: monospace; }
.sent-tag { color: #067647; background: #ecfdf3; border-radius: 4px; padding: 0 6px; font-size: 12px; }
.positions { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
.position-chip {
  display: inline-flex; flex-direction: column; align-items: center; gap: 2px;
  min-width: 64px; border: 1px solid var(--border); border-radius: 8px; padding: 6px 8px;
  background: #f9fafb; font-style: normal;
}
.position-chip em { font-style: normal; font-size: 11px; color: var(--muted); }
.position-chip.occupied { border-color: #6ce9a6; background: #ecfdf3; }
.position-chip.missing { border-style: dashed; border-color: #fda29b; background: #fef3f2; }
.position-chip.duplicate { box-shadow: inset 0 0 0 1px #f79009; }
.pv { font-size: 16px; }
.miss { color: #b42318; font-size: 12px; }
.dup { color: #b54708; font-size: 10px; text-align: center; }
.samples-line, .aggregate-line { font-size: 13px; margin: 6px 0; }
.sample-value code, .sent-values { background: #f2f4f7; border-radius: 4px; padding: 1px 6px; }
.zero-hint { color: #b54708; margin-left: 4px; }
.muted { color: var(--muted); }
.missing-box { font-size: 13px; margin: 8px 0; padding: 6px 8px; background: #fff;
  border-radius: 6px; border: 1px dotted var(--border); }
.missing-label { color: #b42318; font-weight: 600; }
.missing-item { display: inline-block; margin-right: 10px; color: #b42318; }
.fill-row { display: flex; align-items: center; gap: 8px; margin-top: 6px; font-size: 12px; }
.fill-row input { flex: 1; border: 1px solid var(--border); border-radius: 6px; padding: 5px 8px; }
.late-row { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
.approve-bar { display: flex; align-items: center; gap: 14px; margin: 16px 0; flex-wrap: wrap; }
.btn.big { padding: 10px 18px; font-size: 15px; }
.dispatch-section { border-top: 1px solid var(--border); padding-top: 12px; }
.dispatch-section h4 { margin: 0 0 10px; font-size: 15px; }
.dispatch-card { border: 1px solid #abefc6; background: #f6fef9; border-radius: 8px;
  padding: 10px 12px; margin-bottom: 10px; }
.dispatch-head { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; font-size: 13px; }
.ok-tag { color: #067647; font-weight: 600; }
.dispatch-windows { margin: 8px 0; padding-left: 20px; font-size: 13px; line-height: 1.9; }
.dispatch-total { font-size: 13px; color: #067647; margin: 4px 0; }
.verify-box { background: #1e293b; color: #e2e8f0; padding: 10px; border-radius: 6px;
  font-size: 12px; overflow-x: auto; margin: 8px 0 0; }
.link { border: none; background: none; color: var(--brand); cursor: pointer; padding: 0; }
</style>
