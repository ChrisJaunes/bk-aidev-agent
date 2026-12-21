import { ref } from 'vue';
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

export function useGoals(mediator: IMediatorModule) {
  const enabled = ref(false);
  const current = ref<GoalInfo | null>();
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
      if (!card.value?.goal_content) card.value = undefined;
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
    if (prev && prev.goal_id !== next.goal_id) ignored.add(prev.goal_id);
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
  async function reconcile(code: string, id: string) {
    const ticket = epoch;
    const data = await mediator.http?.fetchClient.get<{
      session_property?: { goal_info?: GoalInfo };
      goal_command?: Receipt;
    }>(`session/${encodeURIComponent(code)}/`, { command_id: id });
    if (data && ticket === epoch && session.value === code) {
      current.value = data.session_property?.goal_info ?? null;
      if (!current.value) card.value = undefined;
    }
    return data?.goal_command;
  }
  async function control(
    code: string,
    g: GoalInfo,
    action: 'pause_goal' | 'cancel_goal' | 'edit',
    id: string,
    text?: string,
  ) {
    const body = { session_code: code, goal_id: g.goal_id };
    let receipt: Receipt | undefined;
    try {
      receipt =
        action === 'edit'
          ? ((await mediator.http?.agent.steer({
              ...body,
              message_id: id,
              input: text,
              execute_kwargs: { stream: true, stream_mode: 'start', persist_input: true, goal_mode: 'enable' },
            })) as Receipt)
          : await mediator.http?.fetchClient.post<Receipt>('session_content/stop/', {
              ...body,
              command_id: id,
              action,
              run_id: g.run_id,
              expected_goal_version: g.goal_version,
            });
    } catch (error) {
      receipt = await reconcile(code, id);
      if (!receipt) throw error;
    }
    if (receipt?.status === 'rejected') throw new Error(receipt.message);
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
  return { enabled, session, current, card, reset, receive, control, reconcile };
}
