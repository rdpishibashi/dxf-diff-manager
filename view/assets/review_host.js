// 図面の viewer（HTML 1枚）を iframe に入れて、書き込みを Streamlit へ渡す部品（st.components.v2）。
// 書き込みの一覧はページ内にも持ち（用紙／モデルの切替や配置の変更で部品が作り直されても戻せる）、
// data は再実行で変えない（大きな HTML を送り直さないため）。
export default function (component) {
  const { data, parentElement, setStateValue } = component;
  const drafts = (window.__rdpiReviewDrafts = window.__rdpiReviewDrafts || {});
  let S = parentElement.__rv;
  if (!S) {
    S = parentElement.__rv = { key: null, seq: 0 };
    S.frame = document.createElement('iframe');
    S.frame.setAttribute('allow', 'fullscreen');
    S.frame.setAttribute('allowfullscreen', '');
    S.frame.style.cssText = 'width:100%;border:0;display:block';
    parentElement.querySelector('#rv-host').appendChild(S.frame);
    S.listener = (event) => {
      if (event.source !== S.frame.contentWindow || !event.data) return;
      const message = event.data;
      if (message.rdpiReview === 'ready') {
        S.frame.contentWindow.postMessage(
          { rdpiReview: 'load', items: drafts[S.key] || S.init, defaultName: S.defaultName }, '*');
      } else if (message.rdpiReview === 'items') {
        drafts[S.key] = message.items;
        S.seq += 1;
        S.set('review', { seq: Date.now() * 1000 + (S.seq % 1000), items: message.items, name: message.name });
      }
    };
  }
  S.set = setStateValue;
  S.init = data.init;
  S.defaultName = data.defaultName;
  S.frame.style.height = data.height + 'px';
  window.addEventListener('message', S.listener);
  if (S.key !== data.key) {
    S.key = data.key;
    S.frame.srcdoc = data.html;
  }
  return () => window.removeEventListener('message', S.listener);
}
