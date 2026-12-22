<template>
  <section
    class="goal-panel"
    aria-label="目标与执行进度"
  >
    <div
      v-if="goal"
      class="goal-row"
    >
      <b>{{ labels[goal.goal_status] }}</b>
      <span class="goal-title">{{ goal.goal_content }}</span>
      <button
        v-if="
          (goal.goal_status === 'running' && helper.agent.isChatting.value) ||
          (goal.goal_status === 'paused' && !helper.agent.goalBlocked())
        "
        type="button"
        @click="draft = goal.goal_content"
      >
        编辑
      </button>
      <button
        v-if="goal.goal_status === 'running' && helper.agent.isChatting.value"
        type="button"
        @click="send('pause_goal')"
      >
        暂停
      </button>
      <button
        v-if="
          ['paused', 'failed'].includes(goal.goal_status) &&
          !helper.agent.isChatting.value &&
          !helper.agent.goalBlocked()
        "
        type="button"
        @click="resume"
      >
        {{ goal.goal_status === 'paused' ? '继续' : '重试' }}
      </button>
      <button
        type="button"
        @click="send('cancel_goal')"
      >
        删除目标
      </button>
    </div>
    <button
      v-if="!helper.agent.isChatting.value && (!goal || ['completed', 'failed'].includes(goal.goal_status))"
      type="button"
      :aria-pressed="goals.enabled.value"
      @click="goals.enabled.value = !goals.enabled.value"
    >
      {{ goals.enabled.value ? '下一条消息将设为目标 ×' : '＋ 设定目标' }}
    </button>
    <form
      v-if="draft !== undefined && goal && !helper.agent.goalBlocked()"
      class="goal-row"
      @submit.prevent="send('edit')"
    >
      <textarea
        v-model="draft"
        aria-label="修改目标全文"
      />
      <button
        type="submit"
        :disabled="!draft.trim()"
      >
        更新目标
      </button>
      <button
        type="button"
        @click="draft = undefined"
      >
        取消
      </button>
    </form>
    <details
      v-if="card?.tasks?.length && (goal || !card.goal_content)"
      open
    >
      <summary>
        执行任务 · {{ card.tasks.filter(t => t.status === 'completed').length }}/{{ card.tasks.length }}
      </summary>
      <div
        v-for="task in card.tasks"
        :key="task.task_id"
        class="goal-row"
        :title="task.description"
      >
        <b>{{ labels[task.status] }}</b
        ><span>{{ task.subject }}</span>
      </div>
    </details>
    <span
      v-if="error"
      role="alert"
      >{{ error }}</span
    >
  </section>
</template>
<script setup lang="ts">
  import { computed, ref, watch } from 'vue';
  import type { IChatHelper } from '../types';
  const props = defineProps<{ helper: IChatHelper }>();
  const goals = props.helper.agent.goals;
  const code = computed(() => props.helper.session.current.value?.sessionCode ?? '');
  const draft = ref<string>();
  const error = ref('');
  const labels = {
    running: '执行中',
    pending: '待执行',
    paused: '已暂停',
    completed: '已完成',
    failed: '失败',
    cancelled: '已取消',
    skipped: '已跳过',
  };
  const goal = goals.visible;
  const card = goals.card;
  let retry: { key: string; id: string } | undefined;
  watch(
    code,
    value => {
      if (goals.session.value !== value) {
        const creating = !goals.session.value && goals.enabled.value;
        goals.reset(value);
        if (creating) goals.enabled.value = true;
      }
      draft.value = undefined;
      error.value = '';
      retry = undefined;
    },
    { immediate: true, flush: 'sync' },
  );
  async function send(action: 'edit' | 'pause_goal' | 'cancel_goal') {
    const g = goal.value;
    if (!g) return;
    const session = code.value,
      text = draft.value;
    const key = JSON.stringify([session, g.goal_id, action, action === 'edit' ? text : [g.goal_version, g.run_id]]);
    const id = retry?.key === key ? retry.id : props.helper.agent.newGoalCommand();
    retry = { key, id };
    error.value = '';
    try {
      if (action === 'edit') {
        if (!text?.trim() || props.helper.agent.goalBlocked()) return;
        await props.helper.agent.editGoal(session, g, text, id);
      } else await goals.control(session, g, action, id);
      if (code.value === session && retry?.id === id) {
        if (draft.value === text) draft.value = undefined;
        retry = undefined;
      }
    } catch (cause) {
      if (code.value !== session || retry?.id !== id) return;
      if (cause instanceof Error && cause.name === 'GoalRejected') {
        retry = undefined;
        error.value = cause.message;
      } else error.value = '操作未确认，请核对目标状态后重试';
    }
  }
  function resume() {
    const g = goal.value;
    if (g)
      void props.helper.agent.resumeGoal(
        {
          goal_action: g.goal_status === 'paused' ? 'continue' : 'retry',
          goal_id: g.goal_id,
          expected_goal_version: g.goal_version,
          previous_run_id: g.run_id,
          command_id: props.helper.agent.newGoalCommand(),
        },
        code.value,
      );
  }
</script>
<style scoped>
  .goal-panel {
    margin: 4px 16px;
    color: #475366;
    font-size: 13px;
    max-height: 32vh;
    overflow: auto;
  }
  .goal-row {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 5px 0;
  }
  .goal-title,
  textarea {
    flex: 1;
    min-width: 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  button,
  summary {
    cursor: pointer;
    color: #1768c4;
    border: 0;
    background: transparent;
    font: inherit;
  }
  button[aria-pressed='true'],
  details {
    border-radius: 6px;
    background: #edf5ff;
    padding: 6px 10px;
  }
  b {
    flex: none;
    font-weight: 500;
  }
  [role='alert'] {
    color: #bc3737;
  }
</style>
