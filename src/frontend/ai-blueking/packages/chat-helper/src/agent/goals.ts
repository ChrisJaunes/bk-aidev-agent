import { computed, ref } from 'vue';
import type { IMediatorModule } from '../mediator';

type Status = 'running' | 'paused' | 'completed' | 'failed' | 'cancelled';
export interface GoalInfo {
  goal_id: string;
  goal_version: number;
  source_message_id: string;
  goal_content: string;
  goal_status: Status;
  run_id: string;
}
export interface Card extends Omit<GoalInfo, 'run_id'> {
  revision: number;
  reason?: string;
  tasks: { task_id: string; subject: string; status: Status | 'skipped' | 'pending'; description: string }[];
}
export interface Receipt {
  status: string;
  message?: string;
}

class GoalRejected extends Error {
  override name = 'GoalRejected';
}

export function useGoals(mediator: IMediatorModule) {
  const enabled = ref(false);
  const current = ref<GoalInfo | null>();
  const visible = computed(() => {
    const value =
      current.value === undefined ? mediator.session?.current?.value?.sessionProperty?.goalInfo : current.value;
    return value?.goal_status === 'completed' || value?.goal_status === 'cancelled' ? null : value;
  });
  const card = ref<Card>();
  const session = ref('');
  const ignored = new Set<string>();
  let run = '',
    epoch = 0;
  function reset(code = '') {
    session.value = code;
    enabled.value = false;
    current.value = undefined;
    card.value = undefined;
    ignored.clear();
    run = '';
    epoch++;
  }
  function receive(code: string, value: unknown) {
    const event = value as { type: string; runId: string; activityType: string; content: Card };
    if (!event || mediator.session?.current?.value?.sessionCode !== code) return;
    if (session.value !== code) reset(code);
    if (event.type === 'RUN_STARTED') {
      run = event.runId;
      if (!card.value?.goal_content || card.value.goal_status === 'completed') card.value = undefined;
    }
    if (event.type !== 'ACTIVITY_SNAPSHOT' || event.activityType !== 'GOAL') return;
    const next = event.content;
    if (!next?.goal_id || ignored.has(next.goal_id) || !Array.isArray(next.tasks)) return;
    const prev = card.value;
    const detail =
      current.value === undefined ? mediator.session.current.value.sessionProperty?.goalInfo : current.value;
    if (detail?.goal_id === next.goal_id && next.goal_version < detail.goal_version) return;
    if (
      prev?.goal_id === next.goal_id &&
      (next.goal_version < prev.goal_version ||
        (next.goal_version === prev.goal_version && next.revision <= prev.revision))
    )
      return;
    epoch++;
    // An ordinary task card may temporarily replace a failed goal before its explicit retry.
    if (prev && prev.goal_id !== next.goal_id && (!prev.goal_content || next.goal_content)) ignored.add(prev.goal_id);
    if (next.goal_content && detail && detail.goal_id !== next.goal_id) ignored.add(detail.goal_id);
    card.value = next;
    if (!next.goal_content) return;
    if (next.goal_status === 'cancelled') {
      if (next.reason !== 'revised') {
        ignored.add(next.goal_id);
        current.value = null;
        card.value = undefined;
      }
      return;
    }
    current.value = { ...next, run_id: run };
  }
  async function reconcile(code: string) {
    const ticket = epoch;
    const data = await mediator.http?.fetchClient.get<{
      session_property?: { goal_info?: GoalInfo };
    }>(`session/${encodeURIComponent(code)}/`, {});
    if (data && ticket === epoch && session.value === code) {
      current.value = data.session_property?.goal_info ?? null;
      if (
        !current.value ||
        current.value.goal_version !== card.value?.goal_version ||
        current.value.goal_id !== card.value.goal_id ||
        current.value.goal_status !== card.value.goal_status
      )
        card.value = undefined;
    }
  }

  async function confirm(code: string, send: () => Promise<Receipt | undefined>, first?: Receipt) {
    let receipt = first ?? (await send());
    for (let attempt = 0; attempt < 12; attempt++) {
      if (session.value !== code) return;
      if (receipt?.status === 'rejected') throw new GoalRejected(receipt.message || '操作已被拒绝');
      if (receipt?.status === 'applied' || receipt?.status === 'unchanged') return receipt;
      if (attempt === 11) throw new Error('操作结果尚未确认');
      await new Promise(resolve => setTimeout(resolve, Math.min(250 * 2 ** attempt, 2000)));
      if (session.value !== code) return;
      receipt = await send();
    }
  }

  async function control(code: string, g: GoalInfo, action: 'pause_goal' | 'cancel_goal', id: string) {
    const body = {
      session_code: code,
      goal_id: g.goal_id,
      command_id: id,
      action,
      run_id: g.run_id,
      expected_goal_version: g.goal_version,
    };
    const receipt = await confirm(code, async () =>
      mediator.http?.fetchClient.post<Receipt>('session_content/stop/', body),
    );
    if (action === 'pause_goal' && receipt?.status === 'applied' && current.value?.goal_status !== 'paused') {
      await reconcile(code);
    }
    if (action === 'cancel_goal' && session.value === code && receipt?.status === 'applied') {
      ignored.add(g.goal_id);
      if ((current.value ?? g).goal_id === g.goal_id) {
        current.value = null;
        card.value = undefined;
        epoch++;
      }
    }
    return receipt;
  }
  return { enabled, session, current, visible, card, reset, receive, control, confirm, reconcile };
}
