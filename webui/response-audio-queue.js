// A later answer can arrive while an earlier response is still streaming earlier TTS.
export class ResponseAudioQueue {
 constructor(play, onFinish = () => {}) {
   this.play = play;
   this.onFinish = onFinish;
   this.responses = new Map();
 }
 start(id) {
   if (!this.has(id)) this.responses.set(id, { chunks: [], done: false });
 }
 has(id) { return this.responses.has(id); }
 get first() { return this.responses.keys().next().value; }
 append(id, chunk) {
   const response = this.responses.get(id);
   if (!response || response.done) return;
   response.chunks.push(chunk);
   this.drain();
 }
 finish(id) {
   const response = this.responses.get(id);
   if (!response) return;
   response.done = true;
   this.drain();
 }
 discard(ids) {
   for (const id of ids) this.responses.delete(id);
   this.drain();
 }
 clear() { this.responses.clear(); }
 drain() {
   for (const [id, response] of this.responses) {
     const chunks = response.chunks;
     response.chunks = [];
     for (const chunk of chunks) this.play(chunk);
     if (!response.done) break;
     this.responses.delete(id);
     this.onFinish(id);
   }
 }
}
