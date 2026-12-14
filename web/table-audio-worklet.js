/* Small, bounded audio queues; capture and playback run off the main UI thread. */
class TableAudio extends AudioWorkletProcessor {
    constructor() {
        super(); this.sources = new Map(); this.capture = new Int16Array(960); this.offset = 0;
        this.muted = false; this.volume = 1;
        this.port.onmessage = ({data}) => {
            if ('muted' in data) this.muted = data.muted;
            if ('volume' in data) this.volume = data.volume;
            if (data.drop) this.sources.delete(data.drop);
            if (data.clear) this.sources.clear();
            if (data.samples) {
                let source = this.sources.get(data.id);
                if (!source) { source = {buffer: new Float32Array(12000), read:0, write:0, count:0, started:false}; this.sources.set(data.id,source); }
                if (source.count + data.samples.length > 9600) { source.read=source.write; source.count=0; source.started=false; }
                for (const sample of data.samples) { source.buffer[source.write]=sample/32768;source.write=(source.write+1)%12000;source.count++; }
            }
        };
    }
    process(inputs, outputs) {
        const input = inputs[0]?.[0]; const output = outputs[0][0];
        if (input && !this.muted) {
            for (const sample of input) {
                this.capture[this.offset++]=Math.round(Math.max(-1,Math.min(1,sample))*32767);
                if(this.offset===960){this.port.postMessage({audio:this.capture.buffer},[this.capture.buffer]);this.capture=new Int16Array(960);this.offset=0;}
            }
        } else this.offset=0;
        for(const source of this.sources.values()) {
            if(!source.started && source.count>=2880)source.started=true;
            if(!source.started)continue;
            for(let i=0;i<output.length;i++) {
                if(!source.count){source.started=false;break;}
                output[i]+=source.buffer[source.read]*this.volume;
                source.read=(source.read+1)%12000;source.count--;
            }
        }
        for(let i=0;i<output.length;i++)output[i]=Math.max(-1,Math.min(1,output[i]));
        return true;
    }
}
registerProcessor('table-audio',TableAudio);
