/* Heroic4e's portable .dnd4e export; no external account credentials needed. */
(() => {
    const game=new URLSearchParams(location.search).get('game');if(!game)return;
    let userId,signature='',replaceId=null;
    const panel=document.createElement('section');panel.className='heroic-import';
    panel.innerHTML='<h2>Heroic4e characters</h2><p><a href="https://heroic4e.com/characters" target="_blank" rel="noopener noreferrer">Open Heroic4e ↗</a> · Export your character as .dnd4e, then import it here.</p><button type="button" id="heroic-import-button">Import Heroic4e character</button><input id="heroic-file" type="file" accept=".dnd4e,.xml" hidden><p id="heroic-status" role="status"></p><div id="heroic-sheets"></div>';
    const mount=()=>{const target=document.getElementById('tokens-tab-content');if(!target)return;target.append(panel);};
    mount();
    const file=panel.querySelector('#heroic-file'),status=panel.querySelector('#heroic-status'),cards=panel.querySelector('#heroic-sheets');
    const endpoint='/api/vtt/table/'+encodeURIComponent(game)+'/';
    async function post(action,body){const response=await fetch(endpoint+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const data=await response.json();if(!response.ok)throw Error(data.error||'Please try again.');return data;}
    panel.querySelector('#heroic-import-button').onclick=()=>{replaceId=null;file.click();};
    file.onchange=async()=>{
        const chosen=file.files[0];if(!chosen)return;const tokenId=replaceId;file.value='';
        if(chosen.size>500000){status.textContent='Choose a .dnd4e export under 500 KB.';return;}
        status.textContent='Importing character...';
        try{const data=await post('character/import',{xml:await chosen.text(),...(tokenId!==null?{token_id:tokenId}:{})});status.textContent=data.name+(tokenId===null?' imported. Use Deploy to place the token on your map.':' updated. Map position and current HP were preserved.');if(typeof fetchState==='function')await fetchState();}
        catch(error){status.textContent=error.message;}
    };
    fetch('/api/vtt/me').then(r=>r.json()).then(d=>{userId=d.user?.id;signature='';if(typeof fetchState==='function')fetchState();});
    window.addEventListener('dice:state',event=>{
        const data=event.detail;const tokens=(data.combatants||[]).filter(t=>t.sheet?.source==='heroic4e');
        const next=JSON.stringify([data.is_owner,userId,tokens.map(t=>[t.id,t.owner,t.sheet])]);if(next===signature)return;signature=next;cards.replaceChildren();
        for(const token of tokens){
            const sheet=token.sheet,details=document.createElement('details'),summary=document.createElement('summary');summary.textContent=sheet.name+' · Level '+sheet.level+' '+sheet.class;details.append(summary);
            const stats=document.createElement('p');stats.textContent='HP '+sheet.hp+' · AC '+sheet.ac+' · Fort '+(sheet.fortitude??'—')+' · Ref '+(sheet.reflex??'—')+' · Will '+(sheet.will??'—')+' · Speed '+(sheet.speed??'—');details.append(stats);
            if(data.is_owner||token.owner===userId){
                const update=document.createElement('button');update.textContent='Update from .dnd4e';update.onclick=()=>{replaceId=token.id;file.click();};details.append(update);
                const select=document.createElement('select');select.setAttribute('aria-label','Roll for '+sheet.name);
                for(const [name,bonus] of Object.entries(sheet.rolls)){const option=document.createElement('option');option.value=name;option.textContent=name+' '+(bonus>=0?'+':'')+bonus;select.append(option);}
                const roll=document.createElement('button');roll.textContent='Roll';roll.disabled=!select.options.length;roll.onclick=async()=>{roll.disabled=true;try{const result=await post('character/roll',{token_id:token.id,stat:select.value});status.textContent=result.message;}catch(error){status.textContent=error.message;}finally{roll.disabled=false;}};details.append(select,roll);
            }
            for(const power of sheet.powers){const item=document.createElement('details'),heading=document.createElement('summary');heading.textContent=power.name+(power.fields['Power Usage']?' · '+power.fields['Power Usage']:'');item.append(heading);for(const [name,value] of Object.entries(power.fields)){const line=document.createElement('p');line.textContent=name+': '+value;item.append(line);}details.append(item);}
            cards.append(details);
        }
    });
})();
