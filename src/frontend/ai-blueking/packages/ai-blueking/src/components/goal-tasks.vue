<template>
  <details :class="progress ? 'progress' : 'record'">
    <summary>
      <template v-if="progress">
        <span
          v-if="card.goal_status === 'running'"
          class="spinner"
          aria-hidden="true"
        ></span>
        {{ step }}
      </template>
      <template v-else>
        <GoalIcon />目标记录 · {{ labels[card.goal_status] }}
        <span
          class="arrow"
          aria-hidden="true"
        ></span>
      </template>
    </summary>
    <div
      v-if="!progress"
      class="content"
    >
      {{ card.goal_content }}
    </div>
    <div
      v-for="task in card.tasks"
      :key="task.task_id"
      class="task"
      :title="task.description"
    >
      <span>{{ labels[task.status] }}</span
      >{{ task.subject }}
    </div>
  </details>
</template>
<script setup lang="ts">
  import { computed } from 'vue';
  import { GoalIcon } from '@blueking/chat-x';
  import type { IChatHelper } from '../types';
  type Card = NonNullable<IChatHelper['agent']['goals']['card']['value']>;
  const props = defineProps<{ card: Card; progress?: boolean }>();
  const labels = {
    running: '执行中',
    pending: '待执行',
    paused: '已暂停',
    completed: '已完成',
    failed: '失败',
    cancelled: '已取消',
    skipped: '已跳过',
  };
  const step = computed(() => {
    const { tasks, goal_status } = props.card;
    const active = tasks.findIndex(t => t.status === 'running');
    const next = active < 0 ? tasks.findIndex(t => t.status === 'pending') : active;
    if (goal_status === 'running' && next >= 0) return `第 ${next + 1} / ${tasks.length} 步`;
    return `${labels[goal_status]} · ${tasks.filter(t => t.status === 'completed').length} / ${tasks.length} 步完成`;
  });
</script>
<style scoped>
  details {
    font-size: var(--ai-font-size, 12px);
    line-height: 20px;
    color: #4d4f56;
    min-width: 0;
  }
  summary {
    display: flex;
    align-items: center;
    gap: 6px;
    width: fit-content;
    cursor: pointer;
    list-style: none;
    border-radius: 4px;
    padding: 4px 10px;
    background: #f0f1f5;
  }
  summary::-webkit-details-marker {
    display: none;
  }
  .progress summary {
    margin: 0 auto 6px;
    padding: 5px 12px;
    border-radius: 12px;
    background: white;
    border: 1px solid #dcdee5;
    color: #313238;
  }
  summary:hover {
    color: #3a84ff;
  }
  .arrow {
    width: 5px;
    height: 5px;
    border: solid currentColor;
    border-width: 0 1.5px 1.5px 0;
    transform: rotate(225deg);
    margin: 3px 2px 0 5px;
  }
  details[open] .arrow {
    transform: rotate(45deg);
    margin-top: -3px;
  }
  .spinner {
    width: 12px;
    height: 12px;
    box-sizing: border-box;
    border: 2px dotted #3a84ff;
    border-top-color: transparent;
    border-radius: 50%;
    animation: spin 1s linear infinite;
  }
  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .spinner {
      animation: none;
    }
  }
  .task,
  .content {
    padding: 4px 0;
    overflow-wrap: anywhere;
  }
  .task {
    display: flex;
    gap: 8px;
  }
  .task span {
    flex: none;
    color: #63656e;
  }
</style>
