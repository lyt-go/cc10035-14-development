import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import CoverageReviewView from '@/views/CoverageReviewView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/coverage', name: 'coverage-review', component: CoverageReviewView },
    { path: '/coverage/:ticketRef', name: 'coverage-ticket', component: CoverageReviewView, props: true },
    { path: '/downsample/review', component: CoverageReviewView },
    { path: '/downsample/coverage', component: CoverageReviewView },
    { path: '/aggregate_sink/review', component: CoverageReviewView },
    { path: '/aggregate_sink/coverage', component: CoverageReviewView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
