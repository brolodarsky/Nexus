/**
 * popup.js — Status inspector, profile label editor, and manual reconnect trigger for the Nexus Browser Bridge popup UI.
 */

let profileInputHydrated = false;

// Populate extension manifest version in the popup UI when available
function renderExtensionVersion() {
  const versionEl = document.getElementById("ext-version");
  if (!versionEl) return;
  try {
    const manifest = chrome.runtime && chrome.runtime.getManifest ? chrome.runtime.getManifest() : null;
    versionEl.textContent = manifest && manifest.version ? `v${manifest.version}` : "—";
  } catch (_err) {
    versionEl.textContent = "—";
  }
}

// Render saved profile label + short UUID into the compact profile header
function renderProfileInfo(profileId, profileLabel, forceInputSync = false) {
  const shortIdEl = document.getElementById("profile-id-short");
  const savedLabelEl = document.getElementById("profile-saved-label");
  const inputEl = document.getElementById("profile-label-input");

  const pid = typeof profileId === "string" ? profileId : "";
  const shortId = pid ? pid.slice(0, 8) : "—";
  if (shortIdEl) {
    shortIdEl.textContent = `id: ${shortId}`;
    shortIdEl.title = pid || "";
  }
  if (savedLabelEl) {
    savedLabelEl.textContent = profileLabel || "—";
  }
  if (inputEl && (forceInputSync || (!profileInputHydrated && document.activeElement !== inputEl))) {
    inputEl.value = profileLabel || "";
    profileInputHydrated = true;
  }
}

// Refresh status metrics displayed in popup.html by messaging background.js
function refreshPopupStatus() {
  renderExtensionVersion();
  chrome.runtime.sendMessage({ type: "NEXUS_GET_POPUP_STATUS" }, (res) => {
    if (chrome.runtime.lastError || !res) {
      return;
    }
    const badge = document.getElementById("status-badge");
    const port8000 = document.getElementById("port-8000");
    const port8765 = document.getElementById("port-8765");
    const tabCounts = document.getElementById("tab-counts");

    const anyConnected = Boolean(res.apiConnected || res.cliConnected);
    badge.textContent = anyConnected ? "Connected" : "Standby";
    badge.className = anyConnected ? "badge connected" : "badge";

    port8000.textContent = res.apiConnected ? "Connected" : "Standby";
    port8765.textContent = res.cliConnected
      ? "Connected"
      : res.apiConnected
      ? "Routed via 8000"
      : "Standby";
    tabCounts.textContent = `${res.tabCount ?? 0} tabs / ${res.groupCount ?? 0} groups`;

    renderProfileInfo(res.profile_id, res.profile_label);
  });
}

// Save updated profile label and push a fresh `hello` over open sockets immediately
function saveProfileLabel() {
  const inputEl = document.getElementById("profile-label-input");
  const statusEl = document.getElementById("profile-save-status");
  if (!inputEl) return;

  const rawLabel = inputEl.value || "";
  if (statusEl) {
    statusEl.textContent = "Saving...";
    statusEl.className = "save-status";
  }

  chrome.runtime.sendMessage({ type: "NEXUS_SET_PROFILE_LABEL", profile_label: rawLabel }, (res) => {
    if (chrome.runtime.lastError || !res || !res.ok) {
      if (statusEl) {
        statusEl.textContent = (res && res.error) || "Failed to save label";
        statusEl.className = "save-status error";
      }
      return;
    }

    renderProfileInfo(res.profile_id, res.profile_label, true);
    if (statusEl) {
      statusEl.textContent = `Saved as "${res.profile_label}"`;
      statusEl.className = "save-status saved";
      setTimeout(() => {
        if (statusEl.textContent === `Saved as "${res.profile_label}"`) {
          statusEl.textContent = "";
          statusEl.className = "save-status";
        }
      }, 2200);
    }
  });
}

document.getElementById("save-profile-btn").addEventListener("click", saveProfileLabel);
document.getElementById("profile-label-input").addEventListener("keydown", (evt) => {
  if (evt.key === "Enter") {
    evt.preventDefault();
    saveProfileLabel();
  }
});

document.getElementById("reconnect-btn").addEventListener("click", () => {
  chrome.runtime.sendMessage({ type: "NEXUS_FORCE_RECONNECT" }, () => {
    setTimeout(refreshPopupStatus, 300);
  });
});

document.addEventListener("DOMContentLoaded", refreshPopupStatus);
