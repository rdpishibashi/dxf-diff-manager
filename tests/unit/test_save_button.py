"""
このテストが守るもの: 保存先を選べるダウンロードボタン（view/save_button.py・view/assets/save_button.js）。

- 部品へ渡すバイト列（ヘッダー長＋ヘッダー＋本体）を JS が元に戻せる（日本語のファイル名を含む）
- 保存の結果の振り分け: 保存・キャンセル・機能なし・拒否・書き込みの失敗。キャンセルと失敗は完了にしない

保存の関数（`// save-core:begin`〜`end`）は Node で実行し、保存ウィンドウは偽物にする。`node` が無いと skip。
本物のウィンドウは実ブラウザで確認する。
"""
import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest

from view import save_button

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node が無いので JS を実行できない")

_RUNNER = r"""
const fs = require('fs');
const source = fs.readFileSync(process.argv[2], 'utf8');
eval(source.slice(source.indexOf('// save-core:begin'), source.indexOf('// save-core:end')));
const packed = new Uint8Array(fs.readFileSync(process.argv[3]));
const { head, body } = unpack(packed.buffer.slice(packed.byteOffset, packed.byteOffset + packed.byteLength));
const fail = (name) => { const e = new Error(name + ' message'); e.name = name; return e; };

async function run(picker) {
  const downloads = [];
  const env = { picker, download: (n, m, b) => downloads.push([n, m, Buffer.from(b).toString()]) };
  return { result: await saveFile(env, head, body), downloads };
}
function handle(written, failAt) {
  return { name: 'chosen.zip', createWritable: async () => ({
    write: async (b) => { if (failAt === 'write') throw fail('NotAllowedError'); written.push(Buffer.from(b).toString()); },
    close: async () => { written.push('closed'); },
    abort: async () => { written.push('aborted'); } }) };
}

(async () => {
  const written = [], broken = [], asked = [];
  const out = {
    head, body: Buffer.from(body).toString(),
    picked: await run(async (options) => { asked.push(options); return handle(written); }),
    cancelled: await run(async () => { throw fail('AbortError'); }),
    refused: await run(async () => { throw fail('SecurityError'); }),
    unsupported: await run(null),
    failed: await run(async () => handle(broken, 'write')),
  };
  console.log(JSON.stringify(Object.assign(out, { written, broken, asked })));
})();
"""


def test_saving_outcomes(tmp_path):
    packed = save_button.pack_payload(b"ZIPDATA", "図面_01.zip", "application/zip", "ZIPでダウンロード", "rdpi-zip")
    (tmp_path / "packed.bin").write_bytes(packed)
    (tmp_path / "run.js").write_text(_RUNNER, encoding="utf-8")
    done = subprocess.run(
        [NODE, str(tmp_path / "run.js"), str(save_button.ASSET_DIR / "save_button.js"), str(tmp_path / "packed.bin")],
        capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)

    assert out["head"] == {"name": "図面_01.zip", "mime": "application/zip", "label": "ZIPでダウンロード", "id": "rdpi-zip"}
    assert out["body"] == "ZIPDATA"

    assert out["picked"] == {"result": {"status": "saved", "method": "picker", "name": "chosen.zip"}, "downloads": []}
    assert out["written"] == ["ZIPDATA", "closed"]
    assert out["asked"] == [{"suggestedName": "図面_01.zip", "id": "rdpi-zip", "startIn": "downloads",
                             "types": [{"description": "ZIP ファイル", "accept": {"application/zip": [".zip"]}}]}]

    assert out["cancelled"] == {"result": {"status": "cancelled"}, "downloads": []}
    fallback = {"result": {"status": "saved", "method": "download", "name": "図面_01.zip"},
                "downloads": [["図面_01.zip", "application/zip", "ZIPDATA"]]}
    assert out["refused"] == fallback and out["unsupported"] == fallback
    assert out["failed"]["result"] == {"status": "error", "message": "NotAllowedError message"}
    assert out["failed"]["downloads"] == [] and out["broken"] == ["aborted"]
