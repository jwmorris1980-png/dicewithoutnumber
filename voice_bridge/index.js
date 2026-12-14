import 'dotenv/config';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { PassThrough } from 'node:stream';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { Client, GatewayIntentBits } from 'discord.js';
import {
  AudioPlayerStatus, EndBehaviorType, StreamType, VoiceConnectionStatus,
  createAudioPlayer, createAudioResource, entersState, joinVoiceChannel,
} from '@discordjs/voice';
import prism from 'prism-media';

const bridgeDir = path.dirname(new URL(import.meta.url).pathname.replace(/^\/(.:)/, '$1'));
const pythonExe = process.env.BRIDGE_PYTHON || path.join(bridgeDir, '..', 'venv', 'Scripts', 'python.exe');

const client = new Client({ intents: [
  GatewayIntentBits.Guilds, GatewayIntentBits.GuildMessages,
  GatewayIntentBits.MessageContent, GatewayIntentBits.GuildVoiceStates,
] });
let connection;
let textChannel;
let speaking = false;
let pending = false;
let awaitingResponse = false;
let activeVoiceRequest;
let speechGeneration = 0;
let speechChain = Promise.resolve();
const player = createAudioPlayer();
player.on('error', error => console.error('PLAYER_ERROR', error));
player.on('stateChange', (oldState, newState) => console.log('PLAYER_STATE', oldState.status, '->', newState.status));

function run(cmd, args) {
  return new Promise((resolve, reject) => {
    const p = spawn(cmd, args); let out = ''; let err = '';
    p.stdout.on('data', d => out += d); p.stderr.on('data', d => err += d);
    p.on('close', code => code === 0 ? resolve(out.trim()) : reject(new Error(err)));
  });
}

let transcriber;
let transcriptionQueue = [];
function startTranscriber() {
  transcriber = spawn(pythonExe, [path.join(bridgeDir, 'transcribe.py')]);
  createInterface({ input: transcriber.stdout }).on('line', line => {
    const request = transcriptionQueue.shift();
    if (!request) return;
    try {
      const result = JSON.parse(line);
      result.error ? request.reject(new Error(result.error)) : request.resolve(result.text || '');
    } catch (error) { request.reject(error); }
  });
  transcriber.stderr.on('data', data => console.error('TRANSCRIBER', data.toString().trim()));
  transcriber.on('close', code => {
    const error = new Error(`Transcriber stopped (${code})`);
    for (const request of transcriptionQueue.splice(0)) request.reject(error);
    transcriber = undefined;
  });
}

function transcribePcm(pcm) {
  if (!transcriber || transcriber.killed) startTranscriber();
  return new Promise((resolve, reject) => {
    transcriptionQueue.push({ resolve, reject });
    transcriber.stdin.write(`${JSON.stringify({ pcm: pcm.toString('base64') })}\n`);
  });
}

startTranscriber();

let ttsWorker;
let ttsQueue = [];
function startTtsWorker() {
  ttsWorker = spawn(pythonExe, [path.join(bridgeDir, 'tts_worker.py')]);
  createInterface({ input: ttsWorker.stdout }).on('line', line => {
    const request = ttsQueue[0];
    if (!request) return;
    try {
      const result = JSON.parse(line);
      if (result.type === 'audio') request.stream.write(Buffer.from(result.data, 'base64'));
      else if (result.type === 'done') {
        ttsQueue.shift(); request.stream.end(); request.resolve();
      } else if (result.type === 'error') {
        ttsQueue.shift(); request.stream.destroy(new Error(result.error)); request.reject(new Error(result.error));
      }
    } catch (error) { request.reject(error); }
  });
  ttsWorker.stderr.on('data', data => console.error('TTS_WORKER', data.toString().trim()));
  ttsWorker.on('close', code => {
    const error = new Error(`TTS worker stopped (${code})`);
    for (const request of ttsQueue.splice(0)) {
      request.stream.destroy();
      request.resolve();
    }
    if (code !== 0) console.error('TTS_WORKER_STOPPED', error.message);
    ttsWorker = undefined;
  });
}

function cancelTts() {
  for (const request of ttsQueue.splice(0)) {
    request.stream.destroy();
    request.resolve();
  }
  if (ttsWorker && !ttsWorker.killed) ttsWorker.kill('SIGKILL');
  ttsWorker = undefined;
  speechChain = Promise.resolve();
}

function synthesizeStream(text) {
  if (!ttsWorker || ttsWorker.killed) startTtsWorker();
  const stream = new PassThrough();
  const completed = new Promise((resolve, reject) => {
    ttsQueue.push({ resolve, reject, stream });
    ttsWorker.stdin.write(`${JSON.stringify({
      id: Date.now(), text, voice: 'en-US-AndrewMultilingualNeural',
    })}\n`);
  });
  return { stream, completed };
}

startTtsWorker();

async function speak(text, generation = speechGeneration) {
  if (!connection || !text) return;
  speaking = true;
  const started = Date.now();
  try {
    const synthesis = synthesizeStream(text.slice(0, 500));
    if (generation !== speechGeneration) return;
    player.play(createAudioResource(synthesis.stream, { inputType: StreamType.Arbitrary }));
    await entersState(player, AudioPlayerStatus.Playing, 10_000);
    console.log('VOICE_TIMING', `tts_first_audio_ms=${Date.now() - started}`);
    console.log('SPEAK_START', text.slice(0, 80));
    await synthesis.completed;
    await new Promise(resolve => player.state.status === AudioPlayerStatus.Idle ? resolve() : player.once(AudioPlayerStatus.Idle, resolve));
    console.log('SPEAK_DONE');
  } catch (error) {
    // Barge-in intentionally stops playback before it reaches Playing.
    if (player.state.status !== AudioPlayerStatus.Idle) console.error('SPEAK_ERROR', error.message);
    else console.log('SPEAK_INTERRUPTED');
  } finally {
    speaking = false;
  }
}

function queueSpeech(text, generation) {
  speechChain = speechChain.catch(() => {}).then(() => generation === speechGeneration ? speak(text, generation) : undefined);
  return speechChain;
}

function requestVoiceResponse(transcript, userId) {
  const generation = ++speechGeneration;
  const started = Date.now();
  awaitingResponse = true;
  return new Promise((resolve, reject) => {
    const socket = net.createConnection({ host: '127.0.0.1', port: Number(process.env.VOICE_API_PORT || 8765) });
    activeVoiceRequest = socket;
    let buffer = '';
    let loggedFirstSentence = false;
    socket.setEncoding('utf8');
    socket.on('connect', () => socket.write(`${JSON.stringify({
      text: transcript, user_id: userId, player_name: `Voice player ${userId}`,
      channel_id: textChannel.id,
    })}\n`));
    socket.on('data', data => {
      buffer += data;
      while (buffer.includes('\n')) {
        const newline = buffer.indexOf('\n');
        const line = buffer.slice(0, newline); buffer = buffer.slice(newline + 1);
        if (!line) continue;
        const event = JSON.parse(line);
        if (event.type === 'sentence') {
          if (!loggedFirstSentence) {
            console.log('VOICE_TIMING', `first_sentence_queue_ms=${Date.now() - started}`);
            loggedFirstSentence = true;
          }
          queueSpeech(event.text, generation);
        } else if (event.type === 'done') {
          awaitingResponse = false;
          resolve(event.text);
        } else if (event.type === 'error') reject(new Error(event.error));
      }
    });
    socket.on('error', reject);
    socket.on('close', () => { if (activeVoiceRequest === socket) activeVoiceRequest = undefined; });
  });
}

async function hear(userId) {
  if (!connection || userId === client.user.id) return;
  // Discord's speaking flag frequently fires from speaker echo while the bot
  // is talking. Treating that as barge-in made replies cut themselves off.
  if (speaking) {
    console.log('ECHO_IGNORED', userId);
    return;
  }
  if (pending) return;
  pending = true;
  console.log('HEAR_START', userId);
  const heardAt = Date.now();
  const pcmChunks = [];
  const opus = connection.receiver.subscribe(userId, { end: { behavior: EndBehaviorType.AfterSilence, duration: 180 } });
  const decoder = new prism.opus.Decoder({ rate: 48000, channels: 2, frameSize: 960 });
  let finalized = false;
  let recordingCutoff;

  async function finalize(discard = false) {
    if (finalized) return;
    finalized = true;
    clearTimeout(recordingCutoff);
    try {
      if (discard || pcmChunks.length === 0) return;
      console.log('VOICE_TIMING', `end_detection_ms=${Date.now() - heardAt}`);
      const sttAt = Date.now();
      const transcript = await transcribePcm(Buffer.concat(pcmChunks));
      console.log('VOICE_TIMING', `stt_ms=${Date.now() - sttAt}`);
      console.log('TRANSCRIPT', transcript);
      const lower = transcript.toLowerCase().trim();
      if (/^(stop|stop talking|quiet|pause|hold on|shut up)[.!]?$/.test(lower)) {
        player.stop(true);
        awaitingResponse = false;
        await textChannel.send('⏹️ Storyteller stopped speaking.');
        return;
      }
      if (/^(leave|disconnect|stop listening)[.!]?$/.test(lower)) {
        player.stop(true);
        awaitingResponse = false;
        connection.destroy();
        connection = undefined;
        await textChannel.send('The Storyteller left voice.');
        return;
      }
      if (transcript.length > 1) await requestVoiceResponse(transcript, userId);
    } catch (e) {
      console.error('STT', e.message);
    } finally {
      pending = false;
    }
  }
  // Discord can keep the speaking event open when a microphone picks up
  // continuous background noise. Cap each utterance so replies stay timely.
  recordingCutoff = setTimeout(() => {
    console.log('HEAR_CUTOFF', userId);
    opus.destroy();
    if (!decoder.writableEnded) decoder.end();
    void finalize();
  }, 12_000);
  opus.on('error', error => {
    console.error('OPUS_STREAM_ERROR', error.message);
    if (!decoder.writableEnded) decoder.end();
    void finalize(true);
  });
  opus.on('close', () => {
    if (!decoder.writableEnded) decoder.end();
    void finalize();
  });
  decoder.on('error', error => {
    // A damaged Discord voice frame should only discard this utterance, not
    // terminate the entire live bridge.
    console.error('OPUS_DECODE_ERROR', error.message);
    opus.unpipe(decoder);
    opus.destroy();
    if (!decoder.writableEnded) decoder.end();
    void finalize(true);
  });
  opus.pipe(decoder);
  decoder.on('data', chunk => pcmChunks.push(chunk));
  decoder.on('end', () => void finalize());
  decoder.on('close', () => void finalize());
}

client.on('messageCreate', async message => {
  if (message.author.id === client.user?.id) {
    return;
  }
  if (message.content.trim().toLowerCase() === '!storyteller stop') {
    player.stop(true);
    awaitingResponse = false;
    if (connection) connection.destroy();
    connection = undefined;
    await message.channel.send('The Storyteller left voice.');
    return;
  }
  if (message.content.trim().toLowerCase() !== '!storyteller voice') return;
  const channel = message.member?.voice?.channel;
  if (!channel) return void message.reply('Join a voice channel first.');
  textChannel = message.channel;
  if (connection) connection.destroy();
  connection = joinVoiceChannel({ channelId: channel.id, guildId: channel.guild.id, adapterCreator: channel.guild.voiceAdapterCreator, selfDeaf: false });
  connection.on('stateChange', (oldState, newState) => console.log('VOICE_STATE', oldState.status, '->', newState.status));
  connection.on('error', error => console.error('VOICE_ERROR', error));
  connection.subscribe(player);
  await entersState(connection, VoiceConnectionStatus.Ready, 20_000);
  connection.receiver.speaking.on('start', hear);
  await message.channel.send('🎭 **Storyteller Without Number joined live voice.**');
  await speak('Storyteller Without Number is listening. What do you do?');
});

client.once('clientReady', () => console.log(`Voice bridge ready as ${client.user.tag}`));
if (!process.env.STORYTELLER_DISCORD_TOKEN) {
  throw new Error('STORYTELLER_DISCORD_TOKEN is required; refusing to reuse the DICE bot identity.');
}
client.login(process.env.STORYTELLER_DISCORD_TOKEN);
