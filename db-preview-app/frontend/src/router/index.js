import { createRouter, createWebHistory } from 'vue-router';
import Dashboard from '../views/Dashboard.vue';
import TableDetail from '../views/TableDetail.vue';

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'dashboard', component: Dashboard },
    { path: '/tables/:name', name: 'table-detail', component: TableDetail, props: true },
  ],
});

export default router;
