/* Live audio relayed by the user's own server over the existing HTTPS connection. */
window.setupTableVoice = function () {
    const $ = id => document.getElementById(id);
    const join=$('voice-join'), mute=$('voice-mute'), leave=$('voice-leave'), list=$('voice-people');
    const say=text=>{$('voice-status').textContent=text;};
    let stream, context, source, audio, socket, peerId, room, pollTimer, pingTimer;
    let generation=0, joining=false, reconnects=0, pollFailures=0, muted=false;
    const known=new Set();
    const settings=document.createElement('details');settings.className='voice-settings';
    settings.innerHTML='<summary>Audio settings</summary><label>Microphone<select id="voice-device"><option value="">System default</option></select></label><label><input id="voice-clean" type="checkbox" checked> Reduce background noise</label><label>Listening volume<input id="voice-volume" type="range" min="0" max="100" value="100"></label>';
    $('voice-audio').before(settings);
    const device=$('voice-device'),clean=$('voice-clean'),volume=$('voice-volume');
    const constraints=()=>({echoCancellation:true,noiseSuppression:clean.checked,autoGainControl:true,
        sampleRate:{ideal:48000},channelCount:{ideal:1},...(device.value?{deviceId:{exact:device.value}}:{})});
    async function api(action,data={}) {
        const response=await fetch('/api/voice/'+action,{method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({...room,peer_id:peerId,...data}),signal:AbortSignal.timeout(8000)});
        const body=await response.json();
        if(!response.ok){const error=Error(body.error||'Voice connection interrupted.');error.status=response.status;throw error;}
        return body;
    }
    async function devices(){
        const selected=device.value;const inputs=(await navigator.mediaDevices.enumerateDevices()).filter(d=>d.kind==='audioinput');
        device.replaceChildren(new Option('System default',''));
        inputs.forEach((d,i)=>device.add(new Option(d.label||'Microphone '+(i+1),d.deviceId)));
        device.value=inputs.some(d=>d.deviceId===selected)?selected:'';
    }
    async function stop(){
        generation++;clearTimeout(pollTimer);clearInterval(pingTimer);
        if(peerId)api('leave').catch(()=>{});
        peerId=null;socket?.close();socket=null;
        source?.disconnect();audio?.disconnect();stream?.getTracks().forEach(t=>t.stop());
        stream=null;source=null;audio=null;
        if(context){context.close().catch(()=>{});context=null;}
        known.clear();list.replaceChildren();join.disabled=false;mute.hidden=leave.hidden=true;
        reconnects=pollFailures=0;say('Microphone off.');
    }
    async function poll(run){
        if(run!==generation||!peerId)return;
        try{
            if(String(activeChannelId||channelId)!==room.channel_id){await stop();say('You changed games. Join voice in the new game.');return;}
            const data=await api('poll');if(run!==generation)return;pollFailures=0;
            const ids=new Set(data.peers.map(p=>p.id));
            for(const id of known)if(!ids.has(id)){audio?.port.postMessage({drop:id});known.delete(id);}
            list.replaceChildren();
            for(const person of data.peers){known.add(person.id);const row=document.createElement('li');row.textContent=person.name+(person.muted?' · muted':' · in voice');list.append(row);}
            pollTimer=setTimeout(()=>poll(run),1500);
        }catch(error){
            if(run!==generation)return;
            if((error.status===401||error.status===403)&&socket?.readyState!==WebSocket.OPEN)return;
            if(++pollFailures>8){await stop();say('Connection lost. Join voice when your internet returns.');return;}
            pollTimer=setTimeout(()=>poll(run),Math.min(1000*pollFailures,5000));
        }
    }
    function retry(run){
        if(run!==generation)return;
        if(++reconnects>8){stop();say('Unable to reconnect. Please join voice again.');return;}
        say('Reconnecting voice automatically...');
        pollTimer=setTimeout(()=>connect(run).catch(()=>retry(run)),Math.min(1000*reconnects,5000));
    }
    async function connect(run){
        const data=await api('join');
        if(run!==generation){api('leave',{peer_id:data.peer_id}).catch(()=>{});return;}
        peerId=data.peer_id;
        const url=new URL('/voice-stream',location.href);url.protocol=location.protocol==='https:'?'wss:':'ws:';
        const ws=new WebSocket(url);socket=ws;ws.binaryType='arraybuffer';
        let ready=false;
        const handshake=setTimeout(()=>{if(!ready)ws.close();},10000);
        ws.onopen=()=>ws.send(JSON.stringify({key:data.media_key}));
        ws.onmessage=event=>{
            if(run!==generation||socket!==ws)return;
            if(typeof event.data==='string'){
                if(event.data==='pong')return;
                const message=JSON.parse(event.data);
                if(message.ready){
                    clearTimeout(handshake);ready=true;reconnects=0;
                    mute.hidden=leave.hidden=false;mute.textContent=muted?'Unmute':'Mute';mute.setAttribute('aria-pressed',String(muted));
                    say(muted?'You are muted.':'Connected through our server. Your microphone is on.');
                    if(muted)api('signal',{muted:true}).catch(()=>{});
                    clearInterval(pingTimer);pingTimer=setInterval(()=>{if(ws.readyState===WebSocket.OPEN)ws.send('ping');},10000);
                    clearTimeout(pollTimer);poll(run);
                }
                return;
            }
            const bytes=new Uint8Array(event.data);const separator=bytes.indexOf(58);
            if(separator!==24||bytes.length!==1945)return;
            const id=new TextDecoder().decode(bytes.subarray(0,separator));
            const samples=new Int16Array(event.data.slice(separator+1));
            audio?.port.postMessage({id,samples},[samples.buffer]);
        };
        ws.onclose=()=>{
            clearTimeout(handshake);
            if(run!==generation||socket!==ws)return;
            clearInterval(pingTimer);clearTimeout(pollTimer);peerId=null;audio?.port.postMessage({clear:true});
            retry(run);
        };
    }
    join.onclick=async()=>{
        if(joining||peerId)return;
        if(!window.isSecureContext||!navigator.mediaDevices?.getUserMedia){say('Open the HTTPS website to use your microphone.');return;}
        if(!guildId||!(activeChannelId||channelId)){say('Open a game first.');return;}
        joining=true;join.disabled=true;const run=++generation;muted=false;
        say('Allow microphone access to join voice.');
        try{
            context=new AudioContext({sampleRate:48000,latencyHint:'interactive'});await context.resume();
            const incoming=await navigator.mediaDevices.getUserMedia({audio:constraints(),video:false});
            if(run!==generation){incoming.getTracks().forEach(t=>t.stop());return;}
            stream=incoming;devices().catch(()=>{});
            await context.audioWorklet.addModule('/static/table-audio-worklet.js');
            if(run!==generation)return;
            audio=new AudioWorkletNode(context,'table-audio',{numberOfInputs:1,numberOfOutputs:1,outputChannelCount:[1]});
            audio.port.postMessage({volume:Number(volume.value)/100});
            source=context.createMediaStreamSource(stream);source.connect(audio);audio.connect(context.destination);
            audio.port.onmessage=({data})=>{
                if(data.audio&&!muted&&socket?.readyState===WebSocket.OPEN&&socket.bufferedAmount<19200)socket.send(data.audio);
            };
            room={guild_id:String(guildId),channel_id:String(activeChannelId||channelId)};
            leave.hidden=false;await connect(run);
        }catch(error){await stop();say(error.name==='NotAllowedError'?'Microphone blocked. Allow it in your browser, then try again.':error.name==='NotFoundError'?'No microphone found. Connect one and try again.':error.message);}
        finally{joining=false;if(!peerId)join.disabled=false;}
    };
    mute.onclick=()=>{
        if(!stream)return;muted=!muted;stream.getAudioTracks()[0].enabled=!muted;audio?.port.postMessage({muted});
        mute.textContent=muted?'Unmute':'Mute';mute.setAttribute('aria-pressed',String(muted));say(muted?'You are muted.':'Microphone on.');
        api('signal',{muted}).catch(()=>{});
    };
    volume.oninput=()=>audio?.port.postMessage({volume:Number(volume.value)/100});
    clean.onchange=async()=>{try{await stream?.getAudioTracks()[0]?.applyConstraints(constraints());}catch(_){say('This microphone cannot change noise control during a call.');}};
    device.onchange=async()=>{
        if(!stream)return;const run=generation;device.disabled=true;
        try{
            const incoming=await navigator.mediaDevices.getUserMedia({audio:constraints(),video:false});
            if(run!==generation){incoming.getTracks().forEach(t=>t.stop());return;}
            incoming.getAudioTracks()[0].enabled=!muted;
            const replacement=context.createMediaStreamSource(incoming);replacement.connect(audio);
            source.disconnect();stream.getTracks().forEach(t=>t.stop());source=replacement;stream=incoming;say('Microphone changed.');
        }catch(_){say('Could not use that microphone. Your previous microphone is still active.');}
        finally{device.disabled=false;}
    };
    leave.onclick=stop;window.addEventListener('pagehide',stop);
};
