<script setup>
import { reactive, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { api } from '../api.js';
import { useI18n } from '../i18n';
import Toggle from './Toggle.vue';

const { t } = useI18n();
const route = useRoute();

// The forced, one-time consent popup for devices updated over the air (an
// existing install that never saw the setup wizard's analytics steps). It is
// gated on a single server flag — analytics.asked — which the clean-install
// wizard already sets, so a freshly set-up device never sees this. Both toggles
// default OFF: a pre-ticked consent box is not valid consent under the GDPR.
const show = ref(false);
const choice = reactive({ osmium: false, lyrion: false });
const saving = ref(false);

async function check() {
  // Only inside the admin (logged in): on login/setup/installer there is no
  // consent to collect yet.
  if (!route.meta.auth) return;
  const r = await api.sys('analytics');
  if (r.ok && r.data && r.data.asked === false) show.value = true;
}

async function save() {
  saving.value = true;
  // Record both choices and mark the user as asked, so this never shows again.
  // A failed call leaves asked=false and the popup returns next load, which is
  // the safe direction (we never silently count a box we could not ask).
  const r = await api.sysPost('analytics', {
    osmium: choice.osmium, lyrion: choice.lyrion, asked: true,
  });
  saving.value = false;
  if (r.ok) show.value = false;
}

// App.vue mounts this once, at login, on a route that is not yet authed — so a
// single onMounted check would run too early and never repeat, which is why the
// popup never appeared in the web admin while the kiosk (which re-polls) worked.
// Re-run the check whenever we enter an authed route and the popup is not already
// up; immediate:true also covers a hard reload while already on an admin page.
watch(() => route.meta.auth, (isAuth) => {
  if (isAuth && !show.value) check();
}, { immediate: true });
</script>

<template>
  <div v-if="show" class="overlay">
    <div class="card" style="width: 460px; max-width: 94vw;">
      <h3>{{ t('analytics.title') }}</h3>
      <p class="sub">{{ t('analytics.intro') }}</p>

      <div class="an-row">
        <div class="an-text">
          <strong>{{ t('analytics.osmiumTitle') }}</strong>
          <p class="muted">{{ t('analytics.osmiumHelp') }}</p>
        </div>
        <Toggle v-model="choice.osmium" />
      </div>

      <div class="an-row">
        <div class="an-text">
          <strong>{{ t('analytics.lyrionTitle') }}</strong>
          <p class="muted">{{ t('analytics.lyrionHelp') }}</p>
        </div>
        <Toggle v-model="choice.lyrion" />
      </div>

      <p class="muted" style="margin-top: 10px;">{{ t('analytics.footer') }}</p>
      <button style="margin-top: 12px;" :disabled="saving" @click="save">
        {{ saving ? t('common.loading') : t('analytics.saveBtn') }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.an-row {
  display: flex; align-items: flex-start; gap: 14px;
  padding: 12px 0; border-top: 1px solid rgba(255, 255, 255, 0.08);
}
.an-text { flex: 1; }
.an-text strong { display: block; margin-bottom: 4px; }
.an-text .muted { margin: 0; }
</style>
