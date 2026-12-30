// 保存先を選べるダウンロードボタン（st.components.v2）。data は view/save_button.py の pack_payload() のバイト列。
// save-core:begin  テストがこの範囲を Node で実行する
function toBytes(data) {
  if (data instanceof Uint8Array) return data;
  if (ArrayBuffer.isView(data)) return new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
  return new Uint8Array(data);
}
function unpack(data) {
  const bytes = toBytes(data);
  const length = new DataView(bytes.buffer, bytes.byteOffset, 4).getUint32(0);
  const head = JSON.parse(new TextDecoder().decode(bytes.subarray(4, 4 + length)));
  return { head, body: bytes.subarray(4 + length) };
}
// env: { picker（showSaveFilePicker。無ければ null）, download(name, mime, body) }
// 返り値: { status: 'saved'|'cancelled'|'error', name, method, message }
async function saveFile(env, head, body) {
  let handle = null;
  if (env.picker) {
    const dot = head.name.lastIndexOf('.');
    try {
      // クリックの直後に呼ぶ（間に待ち時間があると、ユーザー操作とみなされず拒否される）
      handle = await env.picker({
        suggestedName: head.name, id: head.id, startIn: 'downloads',
        types: [{ description: head.name.slice(dot + 1).toUpperCase() + ' ファイル',
                  accept: { [head.mime]: [head.name.slice(dot)] } }],
      });
    } catch (error) {
      if (error && error.name === 'AbortError') return { status: 'cancelled' };
      handle = null;  // 別オリジンの枠などで拒否されたら、従来の保存にする
    }
  }
  if (!handle) {
    env.download(head.name, head.mime, body);
    return { status: 'saved', method: 'download', name: head.name };
  }
  let writable = null;
  try {
    writable = await handle.createWritable();
    await writable.write(body);
    await writable.close();
  } catch (error) {
    try { if (writable) await writable.abort(); } catch (ignored) {}
    return { status: 'error', message: (error && error.message) || String(error) };
  }
  return { status: 'saved', method: 'picker', name: handle.name };
}
// save-core:end

export default function (component) {
  const { data, parentElement, setTriggerValue } = component;
  const root = parentElement.querySelector('#save-root');
  let button = root.querySelector('button');
  if (!button) {
    const box = document.createElement('div');
    box.className = 'rdpi-save';
    button = document.createElement('button');
    button.type = 'button';
    box.append(button, document.createElement('span'));
    root.appendChild(box);
  }
  const status = button.nextElementSibling;
  const { head, body } = unpack(data);
  if (button.dataset.name !== head.name) { status.textContent = ''; status.className = ''; }
  button.dataset.name = head.name;
  button.textContent = head.label;

  button.onclick = async () => {
    const env = {
      picker: window.showSaveFilePicker ? window.showSaveFilePicker.bind(window) : null,
      download(name, mime, content) {
        const url = URL.createObjectURL(new Blob([content], { type: mime }));
        const link = document.createElement('a');
        link.href = url;
        link.download = name;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 60000);
      },
    };
    button.disabled = true;
    status.textContent = '';
    status.className = '';
    try {
      const result = await saveFile(env, head, body);
      if (result.status === 'saved') {
        status.textContent = result.method === 'picker' ? '保存しました: ' + result.name : 'ダウンロードしました: ' + result.name;
        setTriggerValue('saved', { name: result.name, method: result.method });
      } else if (result.status === 'error') {
        status.textContent = '保存できませんでした: ' + result.message;
        status.className = 'err';
      }
    } finally {
      button.disabled = false;
    }
  };
}
