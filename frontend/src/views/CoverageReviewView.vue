<template>
  <section class="page" data-module="coverage-review">
    <header class="page-head">
      <div>
        <h2>覆盖核准与审核详情</h2>
        <p class="page-desc">
          审查员按采样窗口核对覆盖情况、查看缺失位置，勾选达标窗口后核准发送；
          聚合分发只消费本单签发时固化的同批样本，迟到样本引发的旧批次组包会被拒绝。
        </p>
      </div>
      <div class="page-actions">
        <RouterLink class="btn" to="/downsample" data-testid="back-to-downsample">
          返回降采样
        </RouterLink>
        <RouterLink class="btn" to="/aggregate_sink" data-testid="back-to-aggregate">
          返回聚合分发
        </RouterLink>
      </div>
    </header>
    <CoverageReviewPanel />
  </section>
</template>

<script setup lang="ts">
import CoverageReviewPanel from '@/components/CoverageReviewPanel.vue'
</script>
