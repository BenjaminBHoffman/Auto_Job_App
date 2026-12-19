// Live conversation: captures the microphone in 80 ms frames (1920 samples at 24 kHz) and plays the Mac's speech as
// it arrives, through a small buffer (three frames) that smooths delivery and refills after an underrun.
const FRAME = 1920;
const BUFFERED = 3;

class DuplexCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Float32Array(FRAME);
    this.filled = 0;
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    let offset = 0;
    while (channel && offset < channel.length) {
      const take = Math.min(channel.length - offset, FRAME - this.filled);
      this.frame.set(channel.subarray(offset, offset + take), this.filled);
      this.filled += take;
      offset += take;
      if (this.filled === FRAME) {
        this.port.postMessage(this.frame.buffer, [this.frame.buffer]);
        this.frame = new Float32Array(FRAME);
        this.filled = 0;
      }
    }
    return true;
  }
}

class DuplexPlayer extends AudioWorkletProcessor {
  constructor() {
    super();
    this.queue = [];
    this.current = null;
    this.position = 0;
    this.playing = false;
    this.port.onmessage = (event) => {
      if (event.data && event.data.clear) {
        this.queue = [];
        this.current = null;
        this.playing = false;
        return;
      }
      this.queue.push(new Float32Array(event.data));
    };
  }

  process(inputs, outputs) {
    const out = outputs[0][0];
    if (!this.playing && this.queue.length < BUFFERED) {
      out.fill(0);
      return true;
    }
    this.playing = true;
    let index = 0;
    while (index < out.length) {
      if (!this.current || this.position >= this.current.length) {
        this.current = this.queue.shift() || null;
        this.position = 0;
        if (!this.current) {
          out.fill(0, index);
          this.playing = false;
          return true;
        }
      }
      const take = Math.min(out.length - index, this.current.length - this.position);
      out.set(this.current.subarray(this.position, this.position + take), index);
      index += take;
      this.position += take;
    }
    return true;
  }
}

registerProcessor("duplex-capture", DuplexCapture);
registerProcessor("duplex-player", DuplexPlayer);
