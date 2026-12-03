const TTS_BASE_URL = "http://127.0.0.1:5050";

const MENU_READ_ID = "piper-tts-read";
const MENU_STOP_ID = "piper-tts-stop";
const MENU_MODELS_PARENT_ID = "piper-tts-models-parent";
const MODEL_ITEM_PREFIX = "piper-tts-model::";
const COMMAND_READ_ID = "read-selection";

async function fetchModelsFromServer() {
  try {
    const resp = await fetch(`${TTS_BASE_URL}/models`, { method: "GET" });
    if (!resp.ok) return [];
    const data = await resp.json();
    return Array.isArray(data.models) ? data.models : [];
  } catch (_) {
    return [];
  }
}

async function rebuildContextMenus() {
  const models = await fetchModelsFromServer();

  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: MENU_READ_ID,
      title: "Read",
      contexts: ["selection"]
    });

    if (models.length > 1) {
      chrome.contextMenus.create({
        id: MENU_MODELS_PARENT_ID,
        title: "Read with model",
        contexts: ["selection"]
      });

      for (const m of models) {
        const label = m.is_default ? `${m.filename} (default)` : m.filename;
        chrome.contextMenus.create({
          id: `${MODEL_ITEM_PREFIX}${m.filename}`,
          parentId: MENU_MODELS_PARENT_ID,
          title: label,
          contexts: ["selection"]
        });
      }
    }

    chrome.contextMenus.create({
      id: MENU_STOP_ID,
      title: "Stop",
      contexts: ["all"]
    });
  });
}

chrome.runtime.onInstalled.addListener(rebuildContextMenus);
chrome.runtime.onStartup.addListener(rebuildContextMenus);

async function sendSpeak(text, model = null, setDefault = false) {
  const cleaned = (text || "").trim();
  if (!cleaned) return;

  const payload = { text: cleaned };
  if (model) {
    payload.model = model;
    payload.set_default = Boolean(setDefault);
  }

  try {
    await fetch(`${TTS_BASE_URL}/speak`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
  } catch (_) {
    // Silent if server is offline
  }
}

async function sendStop() {
  try {
    await fetch(`${TTS_BASE_URL}/stop`, { method: "POST" });
  } catch (_) {
    // Silent if server is offline
  }
}

async function getSelectedTextInActiveTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.id) return "";

  try {
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => (window.getSelection ? window.getSelection().toString() : "")
    });
    return (result || "").trim();
  } catch (_) {
    return "";
  }
}

chrome.contextMenus.onClicked.addListener(async (info) => {
  if (info.menuItemId === MENU_READ_ID) {
    await sendSpeak(info.selectionText || "");
    return;
  }

  if (info.menuItemId === MENU_STOP_ID) {
    await sendStop();
    return;
  }

  if (typeof info.menuItemId === "string" && info.menuItemId.startsWith(MODEL_ITEM_PREFIX)) {
    const chosenModel = info.menuItemId.slice(MODEL_ITEM_PREFIX.length);
    await sendSpeak(info.selectionText || "", chosenModel, true);
    await rebuildContextMenus();
  }
});

chrome.commands.onCommand.addListener(async (command) => {
  if (command !== COMMAND_READ_ID) return;
  const selectedText = await getSelectedTextInActiveTab();
  if (selectedText.length > 0) {
    await sendSpeak(selectedText);
  }
});
