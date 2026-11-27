const bridge = window.AstrBotPluginView;

const state = {
  rules: [],
  records: [],
};

const dom = {
  status: document.getElementById("status"),
  rules: document.getElementById("rules"),
  records: document.getElementById("records"),
  empty: document.getElementById("empty"),
  count: document.getElementById("count"),
};

function showStatus(message, kind = "info") {
  dom.status.hidden = false;
  dom.status.textContent = message;
  dom.status.dataset.kind = kind;
  window.clearTimeout(showStatus.timer);
  showStatus.timer = window.setTimeout(() => {
    dom.status.hidden = true;
  }, 3200);
}

function textCell(value) {
  const cell = document.createElement("td");
  cell.textContent = value || "-";
  cell.title = value || "";
  return cell;
}

function renderRules() {
  dom.rules.replaceChildren();
  state.rules.forEach((rule, index) => {
    const row = document.createElement("div");
    row.className = "rule-row";

    const input = document.createElement("input");
    input.type = "text";
    input.value = rule;
    input.placeholder = "例如：您今天已经签到过了";
    input.addEventListener("input", () => {
      state.rules[index] = input.value;
    });

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "icon danger";
    remove.textContent = "删除";
    remove.addEventListener("click", () => {
      state.rules.splice(index, 1);
      renderRules();
    });

    row.append(input, remove);
    dom.rules.append(row);
  });
  if (!state.rules.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "还没有规则，点击「添加一行」创建。";
    dom.rules.append(empty);
  }
}

function renderRecords() {
  dom.records.replaceChildren();
  dom.count.textContent = `${state.records.length} 条`;
  dom.empty.hidden = state.records.length > 0;

  state.records.forEach((record) => {
    const row = document.createElement("tr");
    row.append(
      textCell(record.nickname || "未获取昵称"),
      textCell(record.user_id),
      textCell(record.command),
      textCell(record.pattern),
      textCell(record.date),
      textCell(String(record.hit_count || 1)),
    );

    const action = document.createElement("td");
    const actionGroup = document.createElement("div");
    actionGroup.className = "row-actions";
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "icon danger";
    remove.textContent = "删除";
    remove.addEventListener("click", async () => {
      try {
        await bridge.apiPost("limit-filter/records/delete", {
          key: record.key,
        });
        await loadState();
      } catch (error) {
        showStatus(`删除失败：${error.message}`, "error");
      }
    });

    const clearUser = document.createElement("button");
    clearUser.type = "button";
    clearUser.className = "icon danger";
    clearUser.textContent = "清除该用户";
    clearUser.addEventListener("click", async () => {
      const nickname = record.nickname || "该用户";
      const platform = record.platform || "当前平台";
      const confirmed = window.confirm(
        `确定清空 ${nickname}（${record.user_id}）在 ${platform} 的所有指令拦截记录吗？清空后可立即重新请求 OmniBot。`,
      );
      if (!confirmed) {
        return;
      }
      try {
        const data = await bridge.apiPost(
          "limit-filter/records/clear-user",
          {
            platform: record.platform || "",
            user_id: record.user_id,
          },
        );
        await loadState();
        showStatus(`已清除该用户 ${Number(data.cleared) || 0} 条记录`);
      } catch (error) {
        showStatus(`清除失败：${error.message}`, "error");
      }
    });

    actionGroup.append(remove, clearUser);
    action.append(actionGroup);
    row.append(action);
    dom.records.append(row);
  });
}

async function loadState() {
  const data = await bridge.apiGet("limit-filter/state");
  state.rules = Array.isArray(data.rules) ? [...data.rules] : [];
  state.records = Array.isArray(data.records) ? [...data.records] : [];
  renderRules();
  renderRecords();
}

async function saveRules() {
  const rules = state.rules
    .map((rule) => rule.trim())
    .filter((rule) => rule.length > 0);
  try {
    const data = await bridge.apiPost("limit-filter/rules/save", { rules });
    state.rules = Array.isArray(data.rules) ? [...data.rules] : rules;
    renderRules();
    showStatus("规则已保存");
  } catch (error) {
    showStatus(`保存失败：${error.message}`, "error");
  }
}

async function clearRecords() {
  if (!state.records.length) {
    return;
  }
  if (!window.confirm("确定清空今天所有拦截记录吗？")) {
    return;
  }
  try {
    await bridge.apiPost("limit-filter/records/clear", {});
    await loadState();
    showStatus("拦截记录已清空");
  } catch (error) {
    showStatus(`清空失败：${error.message}`, "error");
  }
}

async function main() {
  if (!bridge) {
    showStatus("未检测到 AstrBot 插件视图 bridge，请从 AstrBot WebUI 打开。", "error");
    return;
  }
  await bridge.ready();
  document.getElementById("refresh").addEventListener("click", async () => {
    try {
      await loadState();
      showStatus("已刷新");
    } catch (error) {
      showStatus(`刷新失败：${error.message}`, "error");
    }
  });
  document.getElementById("add-rule").addEventListener("click", () => {
    state.rules.push("");
    renderRules();
    const inputs = dom.rules.querySelectorAll("input");
    inputs[inputs.length - 1]?.focus();
  });
  document.getElementById("save-rules").addEventListener("click", saveRules);
  document.getElementById("clear-records").addEventListener("click", clearRecords);
  try {
    await loadState();
  } catch (error) {
    showStatus(`加载失败：${error.message}`, "error");
  }
}

main();
