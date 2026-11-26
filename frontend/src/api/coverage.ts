/** 覆盖核准签发 / 聚合分发同批回查的接口封装。
 *  另导出一个全局 tick，供工作台通用动作按钮触发审核面板刷新。 */
import { ref } from 'vue'

import { request } from './client'

export const ACTIVE_TICKET = 'COV-0001'
export const coverageTick = ref(0)

/** 任意覆盖相关写操作完成后调用，让页面上所有审核面板重新拉取。 */
export function bumpCoverage(): void {
  coverageTick.value += 1
}

export type SampleView = {
  sample_id: string
  position: number
  value: number | string | null
  deliveries: number
  duplicate: boolean
  late: boolean
}

export type WindowView = {
  id: number
  window_id: string
  code: string
  name: string
  expected_points: number
  required_points: number
  threshold: number
  valid_points: number
  coverage: number
  coverage_percent: number
  qualified: boolean
  missing_positions: number[]
  values: Array<number | string>
  aggregate_value: number | null
  aggregates: Record<string, number>
  agg_function?: string
  revision: number
  batch_token: string
  dispatched: boolean
  可签发?: boolean
  有效点数?: number
  缺失位置?: string[]
  samples: SampleView[]
}

export type DispatchWindow = {
  window_id: string
  code: string
  name: string
  valid_points: number
  sample_count: number
  values: Array<number | string>
  aggregate_value: number | null
  digest: string
  batch_token: string
}

export type Dispatch = {
  id: number
  dispatch_id: string
  package_id: string
  issuance_id: string
  ticket_id: string
  batch_token: string
  digest: string
  topic: string
  sent_at: string
  status: string
  windows: DispatchWindow[]
  values: Array<number | string>
  sample_count: number
  window_count: number
  same_batch: boolean
}

export type TicketDetail = {
  ok?: boolean
  id: number
  ticket_id: string
  status: string
  expected_points: number
  coverage_threshold: number
  windows: WindowView[]
  issuances: Array<Record<string, unknown>>
  dispatches: Dispatch[]
  conflicts?: Array<Record<string, unknown>>
  [key: string]: unknown
}

export type ApiResult<T = Record<string, unknown>> = {
  status: number
  body: T
}

async function readJson<T>(response: Response): Promise<T> {
  return (await response.json()) as T
}

export async function fetchTicket(
  ticketRef: string | number = ACTIVE_TICKET,
): Promise<TicketDetail> {
  const response = await request(`/api/coverage/tickets/${ticketRef}`)
  return readJson<TicketDetail>(response)
}

export async function fetchDispatches(): Promise<{ items: Dispatch[]; total: number }> {
  const response = await request('/api/coverage/dispatches')
  return readJson(response)
}

async function postJson(path: string, body: unknown): Promise<ApiResult> {
  const response = await request(path, {
    method: 'POST',
    body: JSON.stringify(body ?? {}),
  })
  let parsed: Record<string, unknown> = {}
  try {
    parsed = (await response.json()) as Record<string, unknown>
  } catch {
    parsed = {}
  }
  return { status: response.status, body: parsed }
}

export function approveTicket(
  selections: Array<Record<string, unknown>>,
  send = true,
): Promise<ApiResult> {
  return postJson(`/api/coverage/tickets/${ACTIVE_TICKET}/approve`, {
    selections,
    send,
    reviewer: '审查员',
  })
}

export function addWindowSample(
  windowId: string,
  position: number | string,
  value: number | string,
): Promise<ApiResult> {
  return postJson(`/api/coverage/tickets/${ACTIVE_TICKET}/samples`, {
    window_id: windowId,
    position,
    value,
  })
}

export function arriveLateSample(): Promise<ApiResult> {
  return postJson(`/api/coverage/tickets/${ACTIVE_TICKET}/late-sample`, {
    window_id: 'W2',
    position: 3,
    value: 10,
  })
}

/** 用调用方持有的（可能已过期的）批次选择去请求组包，服务端做乐观冲突校验。 */
export function packageWith(
  selections: Array<Record<string, unknown>>,
): Promise<ApiResult> {
  return postJson('/api/aggregate_sink/dispatch', { selections })
}

export function verifyDispatch(dispatchId: string): Promise<ApiResult> {
  return request(`/api/coverage/verify/${dispatchId}`).then(async (response) => ({
    status: response.status,
    body: (await response.json()) as Record<string, unknown>,
  }))
}

export function resetCoverage(): Promise<ApiResult> {
  return postJson('/api/coverage/reset', {})
}
