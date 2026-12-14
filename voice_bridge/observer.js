import fs from 'node:fs';
import { Client, GatewayIntentBits } from 'discord.js';
import { EndBehaviorType, VoiceConnectionStatus, entersState, joinVoiceChannel } from '@discordjs/voice';
import dotenv from 'dotenv';

const env = dotenv.parse(fs.readFileSync('/home/ubuntu/.dicewithoutnumber/.env'));
const client = new Client({ intents: [GatewayIntentBits.Guilds, GatewayIntentBits.GuildVoiceStates] });
const guildId = '1210608777917767740';
const channelId = '1210608778492518413';
const storytellerId = '1467924654382649499';

client.once('clientReady', async () => {
  const guild = await client.guilds.fetch(guildId);
  const channel = await guild.channels.fetch(channelId);
  const connection = joinVoiceChannel({ channelId, guildId, adapterCreator: guild.voiceAdapterCreator, selfDeaf: false });
  await entersState(connection, VoiceConnectionStatus.Ready, 20_000);
  console.log('OBSERVER_READY');
  connection.receiver.speaking.on('start', userId => {
    if (userId !== storytellerId) return;
    console.log('STORYTELLER_SPEAKING_START');
    let packets = 0; let bytes = 0;
    const stream = connection.receiver.subscribe(userId, { end: { behavior: EndBehaviorType.AfterSilence, duration: 1000 } });
    stream.on('data', chunk => { packets += 1; bytes += chunk.length; });
    stream.on('end', () => console.log(`STORYTELLER_AUDIO packets=${packets} bytes=${bytes}`));
  });
});
client.login(env.DISCORD_TOKEN);
