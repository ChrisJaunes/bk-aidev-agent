import { mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import { nextTick, ref } from 'vue';
import type { IChatHelper } from '../../types';
import GoalPanel from '../goal-panel.vue';
import GoalTasks from '../goal-tasks.vue';

it('目标记录和当前步骤默认收起，暂停后保留编辑和继续入口', async () => {
  const card = ref({
    goal_id: 'g',
    goal_content: '整理本周的发布记录，补充灰度验证数据并导出 Word 周报',
    goal_status: 'running',
    tasks: ['completed', 'running', 'pending', 'pending'].map((status, i) => ({
      task_id: String(i),
      subject: '任务' + i,
      status,
      description: '',
    })),
  });
  const isChatting = ref(true);
  const helper = {
    session: { current: ref({ sessionCode: 's' }) },
    agent: {
      isChatting,
      goalBlocked: vi.fn(() => false),
      goals: { session: ref('s'), visible: card, card, enabled: ref(false) },
    },
  } as unknown as IChatHelper;
  const record = mount(GoalTasks, { props: { card: helper.agent.goals.card.value! } });
  expect(record.get('summary').text()).toContain('目标记录 · 执行中');
  expect(record.get('details').element.open).toBe(false);
  const panel = mount(GoalPanel, { props: { helper } });
  expect(panel.get('summary').text()).toBe('第 2 / 4 步');
  expect(panel.get('details').element.open).toBe(false);
  expect(panel.findAll('.task')).toHaveLength(4);
  expect(panel.get('.goal-label').text()).toBe('进行中的目标');
  expect(panel.find('[aria-label="暂停目标"]').exists()).toBe(true);
  expect(panel.find('[aria-label="删除目标"] svg').exists()).toBe(true);
  isChatting.value = false;
  card.value.goal_status = 'paused';
  await nextTick();
  expect(panel.find('.spinner').exists()).toBe(false);
  expect(panel.text()).toContain('继续');
  await panel.get('[aria-label="编辑目标"]').trigger('click');
  expect(panel.get('textarea').element.value).toBe(card.value.goal_content);
  panel.unmount();
  record.unmount();
});
