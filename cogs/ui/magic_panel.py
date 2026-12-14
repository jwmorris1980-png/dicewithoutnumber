"""Private spell/art resource controls for saved WWN characters."""
import discord
from services.magic_resources import MagicResources, remaining


class MagicPanel(discord.ui.View):
    def __init__(self, controller, user_id, name, section='spells', page=0):
        super().__init__(timeout=900)
        self.controller,self.user_id,self.name=controller,user_id,name
        self.section,self.page=section,page
        self.service=MagicResources(controller.bot.db)
        self.profile,self.state=self.service.read(user_id,name)
        for label,destination in [('Spells','spells'),('Arts','arts')]:
            async def choose(interaction,destination=destination):
                await self.redraw(interaction,destination)
            self.button(label,choose,0)
        self.button('Characters',self.characters,0)
        self.button('Combat',self.combat,0)
        self.button('Skills',self.skills,0)
        entries=list(self.profile[section].items())
        self.page=min(page,max(0,(len(entries)-1)//10))
        for i,(ident,definition) in enumerate(entries[self.page*10:self.page*10+10]):
            async def use(interaction,ident=ident):
                await self.act(interaction,'cast' if self.section=='spells' else 'art',ident)
            held=any(c['id']==ident and c['duration']=='duration' for c in self.state['commitments'])
            label=('End: ' if held else 'Active: ' if ident in self.state['active'] else '')+definition['name']
            self.button(label[:80],use,1+i//5)
        for label,destination in [('Previous',self.page-1),('Next',self.page+1)]:
            if 0<=destination and destination*10<len(entries):
                async def navigate(interaction,destination=destination):
                    await self.redraw(interaction,page=destination)
                self.button(label,navigate,3)
        self.button('Refresh Magic',self.redraw,3)
        if self.state.get('hung'):
            async def release(interaction):await self.act(interaction,'release')
            self.button('Release held spell',release,3)
        self.button('End Scene',self.scene,4)
        self.button('Rest',self.rest,4)
        self.button('Undo',self.undo,4)

    def button(self,label,callback,row):
        button=discord.ui.Button(label=label,row=row)
        button.callback=callback
        self.add_item(button)

    def content(self):
        p,s=self.profile,self.state
        pools=' · '.join(f'{k.title()}: {remaining(s,p,k)}/{v} Effort free' for k,v in p['pools'].items())
        text=f'**{discord.utils.escape_markdown(self.name)} — Magic**\n{pools}\nDaily castings: **{max(0,p["casts"]-s["casts"])}/{p["casts"]}**\n'
        text+=f'**{self.section.title()}** · Page {self.page+1} · Only imported prepared spells and learned active arts.\n'
        text+='Tracks resources; your table resolves targets, timing, armor restrictions, effects and System Strain. Magic skill checks do not spend Effort.\n'
        if not p[self.section]:text+='No available entries. Prepare spells on your sheet and reimport through Manage.\n'
        if p['problems']:text+=' '.join(p['problems'])+'\n'
        return text

    async def interaction_check(self,interaction):
        if interaction.user.id!=self.user_id:
            await interaction.response.send_message('Use /panel for your own character.',ephemeral=True)
            return False
        return await self.controller.allowed(interaction)

    async def redraw(self,interaction,section=None,page=0):
        if not await self.interaction_check(interaction):return
        try:
            view=MagicPanel(self.controller,self.user_id,self.name,section or self.section,page)
        except ValueError as exc:
            await interaction.response.send_message(str(exc),ephemeral=True)
            return
        await interaction.response.edit_message(content=view.content(),view=view,allowed_mentions=discord.AllowedMentions.none())
        self.stop()

    async def act(self,interaction,action,ident=''):
        if not await self.interaction_check(interaction):return
        if action=='art' and ident=='art-hm-hang-sorcery':
            await interaction.response.send_message('Choose a prepared spell to cast and hold. This spends one casting and one scene Effort.',
                view=HangChoice(self),ephemeral=True)
            return
        try:
            message=self.service.change(self.user_id,self.name,self.state['revision'],self.profile['signature'],action,ident,interaction.id)
            view=MagicPanel(self.controller,self.user_id,self.name,self.section,self.page)
        except ValueError as exc:
            await interaction.response.send_message(str(exc),ephemeral=True)
            return
        await interaction.response.edit_message(content=view.content()+'\n'+discord.utils.escape_markdown(message),view=view,
                                                allowed_mentions=discord.AllowedMentions.none())
        self.stop()

    async def scene(self,interaction):
        if await self.interaction_check(interaction):
            await interaction.response.send_message('Has the GM ended the scene? This frees scene Effort only.',
                view=ConfirmRecovery(self,'scene'),ephemeral=True)

    async def rest(self,interaction):
        if await self.interaction_check(interaction):
            await interaction.response.send_message('Confirm a comfortable full night of rest, with food and basic comforts. This restores daily castings and day/scene Effort. Maintained powers keep their commitments.',
                view=ConfirmRecovery(self,'rest'),ephemeral=True)

    async def undo(self,interaction):await self.act(interaction,'undo')

    async def sheet(self,interaction,section):
        if not await self.interaction_check(interaction):return
        from cogs.ui.channel_roll_trial import MovingCharacterView
        view=MovingCharacterView(self.controller,self.user_id,self.name,section=section)
        await interaction.response.edit_message(content=view.content(),view=view)

    async def combat(self,interaction):await self.sheet(interaction,'combat')
    async def skills(self,interaction):await self.sheet(interaction,'skills')
    async def characters(self,interaction):
        if not await self.interaction_check(interaction):return
        from services.public_panels import CharacterButtons
        view=CharacterButtons(self.controller,self.user_id,self.controller.bot.db.get_user_characters(self.user_id))
        await interaction.response.edit_message(content='**Your characters**',view=view)


class ConfirmRecovery(discord.ui.View):
    def __init__(self,panel,action):
        super().__init__(timeout=120)
        self.panel,self.action=panel,action

    @discord.ui.button(label='Confirm',style=discord.ButtonStyle.primary)
    async def confirm(self,interaction,button):
        await self.panel.act(interaction,self.action)
        self.stop()

    @discord.ui.button(label='Cancel')
    async def cancel(self,interaction,button):
        if await self.panel.interaction_check(interaction):
            await interaction.response.edit_message(content='Cancelled. Resources unchanged.',view=None)
            self.stop()


class HangChoice(discord.ui.View):
    def __init__(self,panel):
        super().__init__(timeout=120)
        for ident,spell in panel.profile['spells'].items():
            button=discord.ui.Button(label=spell['name'][:80])
            async def choose(interaction,ident=ident):
                await panel.act(interaction,'hang',ident)
                self.stop()
            button.callback=choose
            self.add_item(button)
