import { describe, expect, it, vi } from 'vitest';
import type { IMediatorModule } from '../mediator';
import { useGoals } from './goals';

function setup() {
  const get = vi.fn();
  const post = vi.fn().mockResolvedValue({ status: 'applied' });
  const goals = useGoals({
    session: { current: { value: { sessionCode: 'a' } } },
    http: { fetchClient: { post, get }, agent: { steer: post } },
  } as unknown as IMediatorModule);
  const send = (goal_version: number, revision: number, overrides = {}, code = 'a') =>
    goals.receive(code, {
      type: 'ACTIVITY_SNAPSHOT',
      activityType: 'GOAL',
      content: {
        goal_id: 'g',
        goal_version,
        revision,
        goal_status: 'running',
        goal_content: '算术',
        tasks: [],
        ...overrides,
      },
    });
  goals.receive('a', { type: 'RUN_STARTED', runId: 'run' });
  return { goals, send, post, get };
}

describe('GOAL snapshots', () => {
  it('rejects older versions, duplicate revisions and events from another session', () => {
    const { goals, send } = setup();
    send(2, 3);
    send(1, 9, { goal_status: 'cancelled', reason: 'revised' });
    send(2, 3, { goal_status: 'failed' });
    send(2, 2);
    send(3, 1, {}, 'b');
    expect(goals.card.value).toMatchObject({ goal_version: 2, revision: 3, goal_status: 'running' });
    send(2, 4, { goal_status: 'completed' });
    expect(goals.current.value?.goal_status).toBe('completed');
    expect(goals.visible.value).toBeNull();
  });

  it('keeps ordinary tasks only for the current run', () => {
    const { goals, send } = setup();
    send(1, 1, { goal_content: '' });
    expect(goals.current.value).toBeUndefined();
    expect(goals.card.value).toBeDefined();
    goals.receive('a', { type: 'RUN_STARTED', runId: 'next' });
    expect(goals.card.value).toBeUndefined();
  });

  it('accepts explicit retry after an unrelated ordinary task card', () => {
    const { goals, send } = setup();
    send(1, 2, { goal_status: 'failed' });
    goals.receive('a', { type: 'RUN_STARTED', runId: 'ordinary' });
    send(1, 1, { goal_id: 'ordinary-task', goal_content: '' });
    expect(goals.current.value?.goal_status).toBe('failed');
    goals.receive('a', { type: 'RUN_STARTED', runId: 'retry' });
    send(1, 3);
    expect(goals.current.value).toMatchObject({ goal_id: 'g', goal_status: 'running', run_id: 'retry' });
  });

  it('binds deletion to the run and ignores late snapshots', async () => {
    const { goals, send, post } = setup();
    send(2, 3);
    await goals.control('a', goals.current.value!, 'cancel_goal', 'c');
    expect(post).toHaveBeenCalledWith('session_content/stop/', {
      session_code: 'a',
      action: 'cancel_goal',
      command_id: 'c',
      run_id: 'run',
      goal_id: 'g',
      expected_goal_version: 2,
    });
    send(2, 4);
    expect(goals.current.value).toBeNull();
    expect(goals.card.value).toBeUndefined();
  });
});

describe('GOAL command receipts', () => {
  it('surfaces a rejection after accepted delivery', async () => {
    const { goals, send, post, get } = setup();
    send(1, 1);
    post
      .mockResolvedValueOnce({ status: 'accepted' })
      .mockResolvedValueOnce({ status: 'rejected', message: '无法暂停' });
    await expect(goals.control('a', goals.current.value!, 'pause_goal', 'p')).rejects.toThrow('无法暂停');
    expect(get).not.toHaveBeenCalled();
    expect(post.mock.calls[0]).toEqual(post.mock.calls[1]);
    expect(goals.current.value?.goal_status).toBe('running');
  });
  it('settles unchanged edits without a new snapshot', async () => {
    const { goals, send, post, get } = setup();
    send(1, 1);
    post.mockResolvedValue({ status: 'unchanged' });
    await expect(goals.confirm('a', post, { status: 'published' })).resolves.toMatchObject({ status: 'unchanged' });
    expect(get).not.toHaveBeenCalled();
    expect(goals.card.value?.revision).toBe(1);
  });
});
