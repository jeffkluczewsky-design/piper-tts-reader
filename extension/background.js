const TTS_BASE_URL = "http://127.0.0.1:5050";

const MENU_READ_ID = "piper-tts-read";
const MENU_STOP_ID = "piper-tts-stop";

function registerContextMenus() {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: MENU_READ_ID,
      title: "Read",
      contexts: ["selection"]
    });

    chrome.contextMenus.create({
      id: MENU_STOP_ID,
      title: "Stop",
      contexts: ["all"]
    });
  });
}

chrome.runtime.onInstalled.addListener(() => {
  registerContextMenus();
});

chrome.runtime.onStartup.addListener(() => {
  registerContextMenus();
});

function sendCommand(endpoint, payload = null) {
  const options = {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    }
  };

  if (payload !== null) {
    options.body = JSON.stringify(payload);
  }

  fetch(`${TTS_BASE_URL}${endpoint}`, options).catch(() => {
    // Intentionally silent in the browser UI if the local server is offline
  });
}

chrome.contextMenus.onClicked.addListener((info) => {
  if (info.menuItemId === MENU_READ_ID) {
    const selectedText = (info.selectionText || "").trim();
    if (selectedText.length > 0) {
      sendCommand("/speak", { text: selectedText });
    }
    return;
  }

  if (info.menuItemId === MENU_STOP_ID) {
    sendCommand("/stop");
  }
});
