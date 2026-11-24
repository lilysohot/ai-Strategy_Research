import { createApp, h } from 'vue'
import { createPinia } from 'pinia'
import { createRouter, createMemoryHistory } from 'vue-router'
import ElementPlus from 'element-plus'
import 'element-plus/dist/index.css'
import ResearchRail from '../../src/components/ResearchRail.vue'
import { useSessionsStore } from '../../src/stores/sessions'

const pinia = createPinia()
const router = createRouter({ history: createMemoryHistory(), routes: [
  { path: '/', component: { render: () => null } },
  { path: '/super-link', name: 'super-link', component: { render: () => null } },
] })
const app = createApp({ render: () => h(ResearchRail) })
app.use(pinia).use(router).use(ElementPlus)
Object.assign(window, { sessionsTest: useSessionsStore(pinia) })
app.mount('#app')
