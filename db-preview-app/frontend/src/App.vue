<template>
  <div class="app-shell">
    <header class="topbar">
      <div class="topbar-inner">
        <div class="brand-row">
          <!-- Icon -->
          <div class="brand-icon-box">
            <svg viewBox="0 0 36 36" fill="none" xmlns="http://www.w3.org/2000/svg" class="brand-icon-svg">
              <rect x="4" y="18" width="6" height="14" rx="2" fill="white"/>
              <rect x="15" y="11" width="6" height="21" rx="2" fill="white"/>
              <rect x="26" y="4"  width="6" height="28" rx="2" fill="white"/>
            </svg>
          </div>
          <!-- Text -->
          <div class="brand-text">
            <div class="brand-name">MD Analytics Space</div>
            <div class="brand-sub">Analytics Management Platform</div>
          </div>
        </div>
        <p class="brand-desc">
          Private and team workspaces to run, store, and share analytics jobs
          (workflows, scripts, models) and their outputs.
        </p>
      </div>
    </header>
    <main class="content">
      <router-view />
    </main>
  </div>
</template>

<script setup>
</script>

<style scoped>
.topbar {
  position: sticky;
  top: 0;
  z-index: 100;
  background: linear-gradient(135deg, #0d2b2b 0%, #0a1f1f 100%);
  border-bottom: 1px solid rgba(255,255,255,0.06);
  padding: 18px 28px 16px;
}

.topbar-inner {
  max-width: 100%;
}

.brand-row {
  display: flex;
  align-items: center;
  gap: 14px;
  margin-bottom: 10px;
}

.brand-icon-box {
  width: 52px;
  height: 52px;
  background: #1a7a6a;
  border-radius: 12px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.brand-icon-svg {
  width: 28px;
  height: 28px;
}

.brand-text {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.brand-name {
  font-size: 26px;
  font-weight: 700;
  color: #ffffff;
  line-height: 1.2;
}

.brand-sub {
  font-size: 14px;
  font-weight: 500;
  color: #2ec4a9;
  line-height: 1.3;
}

.brand-desc {
  font-size: 12px;
  color: rgba(255,255,255,0.5);
  margin: 0;
  line-height: 1.5;
}

</style>
