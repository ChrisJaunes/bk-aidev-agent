<template>
  <section
    class="goal-panel"
    aria-label="目标与执行进度"
  >
    <GoalTasks
      v-if="card?.tasks?.length && (goal || !card.goal_content)"
      :card="card"
      progress
    />
    <div
      v-if="goal"
      class="goal-card"
    >
      <div class="goal-row">
        <GoalIcon />
        <span class="goal-label">{{
          goal.goal_status === 'running' ? '进行中的目标' : labels[goal.goal_status] + '的目标'
        }}</span>
        <button
          v-if="
            (goal.goal_status === 'running' && helper.agent.isChatting.value) ||
            (goal.goal_status === 'paused' && !helper.agent.goalBlocked())
          "
          type="button"
          title="编辑目标"
          aria-label="编辑目标"
          @click="draft = goal.goal_content"
        >
          <EditIcon />
        </button>
        <button
          v-if="goal.goal_status === 'running' && helper.agent.isChatting.value"
          type="button"
          title="暂停目标"
          aria-label="暂停目标"
          @click="send('pause_goal')"
        >
          <svg
            width="14"
            height="14"
            viewBox="0 0 16 16"
            aria-hidden="true"
          >
            <path
              stroke="currentColor"
              stroke-width="2"
              d="M5 2v12M11 2v12"
            />
          </svg>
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
          title="删除目标"
          aria-label="删除目标"
          @click="send('cancel_goal')"
        >
          <DeleteIcon />
        </button>
      </div>
      <div class="goal-title">{{ goal.goal_content }}</div>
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
    <span
      v-if="error"
      role="alert"
      >{{ error }}</span
    >
  </section>
</template>
<script setup lang="ts">
  import { computed, ref, watch } from 'vue';
  import { GoalIcon, EditIcon, DeleteIcon } from '@blueking/chat-x';
  import GoalTasks from './goal-tasks.vue';
  import type { IChatHelper } from '../types';
  const props = defineProps<{ helper: IChatHelper }>();
  const goals = props.helper.agent.goals;
  const code = computed(() => props.helper.session.current.value?.sessionCode ?? '');
  const draft = ref<string>();
  const error = ref('');
  const labels = {
    running: '执行中',
    paused: '已暂停',
    completed: '已完成',
    failed: '执行失败',
    cancelled: '已取消',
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
    box-sizing: border-box;
    width: 100%;
    max-width: 1032px;
    margin: 0 auto;
    padding: 4px 16px;
    max-height: 32vh;
    overflow: auto;
    color: #4d4f56;
    font-size: var(--ai-font-size, 12px);
    line-height: var(--ai-line-height, 20px);
  }
  .goal-panel:empty {
    display: none;
  }
  .goal-card {
    padding: 8px 12px;
    background: white;
    border: 1px solid #eaebf0;
    border-radius: 16px;
    box-shadow: 0 1px 8px #00000012;
  }
  .goal-row {
    display: flex;
    align-items: center;
    gap: 4px;
    color: #979ba5;
  }
  .goal-label {
    flex: 1;
  }
  .goal-title,
  textarea {
    min-width: 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    margin-top: 4px;
  }
  textarea {
    flex: 1;
  }
  button {
    cursor: pointer;
    color: #1768c4;
    border: 0;
    background: transparent;
    font: inherit;
  }
  button[aria-label] {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: inherit;
    padding: 0;
    width: 22px;
    height: 22px;
    border-radius: 4px;
  }
  button[aria-label] :deep(svg) {
    width: 14px;
    height: 14px;
  }
  button:hover,
  button[aria-pressed='true'] {
    color: #1768c4;
    background: #edf5ff;
    border-radius: 4px;
  }
  button[aria-label='删除目标']:hover,
  [role='alert'] {
    color: #bc3737;
  }
  button:disabled {
    cursor: not-allowed;
    opacity: 0.5;
  }
</style>
