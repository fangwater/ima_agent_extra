// Reuse the live browser process; credentials remain in its memory.
const fs=require('fs'),path=require('path');
const {fileURLToPath}=require('url');
const ROOT=path.resolve(__dirname,'..');
class BrowserBridge {
  constructor(ws) {
    this.ws = ws; this.next = 1; this.pending = new Map();
    ws.onmessage = event => {
      const message = JSON.parse(event.data);
      if (!message.id) return;
      const wait = this.pending.get(message.id);
      if (!wait) return;
      this.pending.delete(message.id);
      if (message.error || message.result?.exceptionDetails) wait.reject(Error(message.error?.message || message.result.exceptionDetails.exception?.description || message.result.exceptionDetails.text));
      else wait.resolve(message.result.result.value);
    };
    ws.onclose = () => { for (const wait of this.pending.values()) wait.reject(Error('Browser session connection closed')); this.pending.clear(); };
  }
  async evaluate(expression) {
    const id = this.next++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method: 'Runtime.evaluate', params: { expression, returnByValue: true, awaitPromise: true } }));
    });
  }
  call(name, argument) { return this.evaluate(`globalThis.__imaBulkBridge.${name}(${JSON.stringify(argument)})`); }
  static async connect() {
    const targets = await (await fetch('http://127.0.0.1:9229/json/list')).json();
    const driver = fs.realpathSync(path.join(ROOT, 'scripts/ima_web_session.cjs'));
    const target = targets.find(item => {
      try { return fs.realpathSync(fileURLToPath(item.url)) === driver; }
      catch { return false; }
    });
    if (!target) throw Error('Authenticated ima browser session not found');
    const socket = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
    return new BrowserBridge(socket);
  }
}

module.exports=BrowserBridge;
