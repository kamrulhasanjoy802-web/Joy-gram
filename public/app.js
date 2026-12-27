"use strict";
/* ── Telegram Mini App bridge (works inside Telegram, harmless outside) ── */
var tg = (window.Telegram && window.Telegram.WebApp) ? window.Telegram.WebApp : null;
if (tg) { try { tg.ready(); tg.expand(); } catch(e){} }
function haptic(kind){
  var sw = document.getElementById('sw-haptic');
  if (sw && !sw.classList.contains('on')) return;
  if (tg && tg.HapticFeedback) { try { tg.HapticFeedback.notificationOccurred(kind || 'success'); } catch(e){} }
  else if (navigator.vibrate) navigator.vibrate(12);
}

/* ── state (in-memory session) ── */
var S = {
  balance:0, earned:0, spent:0, xp:0, level:1, tasksDone:0,
  dailyClaimed:false, streakDay:0, refEarned:0, refCount:0, refToday:0,
  verified:[]
};
/* প্রতিটি ইউজারের ব্যালান্স আলাদা সেভ থাকে (সার্ভার লাইভ হলে সার্ভারই আসল) */
var STATE_KEY = "joygram_state_" + ((tg && tg.initDataUnsafe && tg.initDataUnsafe.user && tg.initDataUnsafe.user.id) || "guest");
try { var _saved = JSON.parse(localStorage.getItem(STATE_KEY) || "null"); if (_saved) S = Object.assign(S, _saved); } catch(e){}
function saveState(){ try { localStorage.setItem(STATE_KEY, JSON.stringify(S)); } catch(e){} }
var PROMO_TYPES = [
  {id:'sub',  name:'সাবস্ক্রাইবার', unit:'জন',   price:12, reward:10, margin:2, min:5,  icon:'i-users', color:'#229ed9'},
  {id:'view', name:'পোস্ট ভিউ',   unit:'ভিউ',   price:3,  reward:2, margin:1, min:5, icon:'i-eye',   color:'#22b573'},
  {id:'react',name:'রিঅ্যাকশন',   unit:'টি',    price:5,  reward:3, margin:2, min:5,  icon:'i-heart', color:'#e5484d'},
  {id:'bot',  name:'বট স্টার্ট',  unit:'জন',    price:36, reward:30, margin:6, min:5,  icon:'i-bot',   color:'#7c5cff'},
  {id:'group',name:'গ্রুপ মেম্বার',unit:'জন',   price:12, reward:10, margin:2, min:5,  icon:'i-send',  color:'#0ea5a4'}
];
var TASKS = [
  {id:1, cat:'channel', icon:'i-send', color:'#229ed9', title:'Tech BD News',        desc:'চ্যানেলে যোগ দিন',        reward:10, left:412},
  {id:2, cat:'channel', icon:'i-send', color:'#7c5cff', title:'Gaming Arena BD',     desc:'চ্যানেলে যোগ দিন',        reward:10, left:268},
  {id:3, cat:'bot',     icon:'i-bot',  color:'#0ea5a4', title:'@MovieFinderBot',     desc:'বট স্টার্ট করুন',          reward:30, left:530},
  {id:4, cat:'post',    icon:'i-eye',  color:'#22b573', title:'ঈদ অফার পোস্ট',        desc:'পোস্টটি ১০ সেকেন্ড দেখুন', reward:2, left:1900, timer:10},
  {id:5, cat:'post',    icon:'i-heart',color:'#e5484d', title:'নতুন গেমের ট্রেলার',   desc:'পোস্টে রিঅ্যাকশন দিন',     reward:3, left:840},
  {id:6, cat:'channel', icon:'i-send', color:'#f5a623', title:'Crypto Signal BD',    desc:'চ্যানেলে যোগ দিন',        reward:10, left:96},
  {id:7, cat:'bot',     icon:'i-bot',  color:'#e5484d', title:'@QuizMasterBot',      desc:'বট স্টার্ট করুন',          reward:30, left:377},
  {id:8, cat:'special', icon:'i-star', color:'#f5a623', title:'দৈনিক কুইজ',           desc:'১টি প্রশ্নের সঠিক উত্তর দিন', reward:5, left:9999, quiz:true},
  {id:9, cat:'special', icon:'i-play', color:'#229ed9', title:'স্পনসর ভিডিও',         desc:'৩০ সেকেন্ডের ভিডিও দেখুন', reward:5, left:1500, timer:15},
  {id:10,cat:'channel', icon:'i-send', color:'#22b573', title:'Study Tips BD',       desc:'চ্যানেলে যোগ দিন',        reward:10, left:603}
];
var promos = [
  {id:1, type:'sub',  target:'@joygamesbd',        qty:200,  done:137,  price:12, status:'active'},
  {id:2, type:'view', target:'t.me/joygamesbd/48', qty:2000, done:1640, price:5,  status:'active'}
];
var txs = [
  {icon:'i-task', color:'#22b573', title:'টাস্ক সম্পন্ন — Tech BD News', amt:12,  when:'আজ ১০:২৪'},
  {icon:'i-mega', color:'#7c5cff', title:'প্রমোশন — @joygamesbd',        amt:-2400, when:'আজ ০৯:১০'},
  {icon:'i-users',color:'#229ed9', title:'রেফারেল বোনাস — রাকিব',        amt:18,  when:'গতকাল'},
  {icon:'i-gift', color:'#f5a623', title:'দৈনিক বোনাস (৩য় দিন)',         amt:20,  when:'গতকাল'},
  {icon:'i-star', color:'#f5a623', title:'টপ-আপ — ৫০০ Joy Coin',           amt:500, when:'২ দিন আগে'}
];
var refs = [];
var leaders = [
  {name:'আরিফুল ইসলাম', pts:9840, color:'#f5a623'},
  {name:'মেহেদী হাসান', pts:8215, color:'#229ed9'},
  {name:'ফারিয়া রহমান', pts:7640, color:'#e5484d'},
  {name:'আপনি (জয়)', pts:3480, color:'#7c5cff', me:true}
];
var PACKS = [
  {pts:500,  stars:50,  tag:''},
  {pts:1100, stars:100, tag:'জনপ্রিয়'},
  {pts:3000, stars:250, tag:'সেরা অফার'},
  {pts:6500, stars:500, tag:''}
];
var promoType = PROMO_TYPES[0], taskFilter = 'all';
/* লাইভ মোডে (Telegram-এর ভেতরে) ডেমো ডেটা দেখানো হবে না — সার্ভার থেকে আসবে */
if (tg && tg.initData) { TASKS = []; promos = []; txs = []; leaders = []; pending = []; }
var pending = [
  {target:'@bdtechdaily', label:'সাবস্ক্রাইবার · ৫০০ জন · ৭,৫০০ Joy Coin'},
  {target:'@foodiebd', label:'পোস্ট ভিউ · ৫,০০০ ভিউ · ২৫,০০০ Joy Coin'}
];
var $ = function(id){ return document.getElementById(id); };
var fmt = function(n){ return n.toLocaleString('en-US'); };
var esc = function(s){ return String(s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];}); };

/* ── navigation ── */
var _curView = 'home';
function go(v){
  var changed = v !== _curView; _curView = v;
  document.querySelectorAll('.view').forEach(function(el){ el.classList.toggle('on', el.id === 'v-'+v); });
  document.querySelectorAll('#bottom-nav button').forEach(function(b){ b.classList.toggle('on', b.dataset.v === v); });
  window.scrollTo({top:0});
  haptic('success');
  // Tab বদলালে মাঝে মাঝে interstitial — shared ৩ মিনিট cooldown-ই
  // সীমা (showInterstitial-এর ভেতরে), admin setting-এ on/off।
  if (changed && typeof SETTINGS !== 'undefined' && SETTINGS.tabSwitchAd
      && typeof showInterstitial === 'function')
    setTimeout(function(){ showInterstitial(); }, 450);
}
var toastTimer;
function toast(msg){
  var t = $('toast'); t.textContent = msg; t.classList.add('on');
  clearTimeout(toastTimer); toastTimer = setTimeout(function(){ t.classList.remove('on'); }, 2000);
}

/* ── balance / stats render ── */
function updateWdCard(){
  var card = document.getElementById("wd-card"); if (!card) return;
  var min = SETTINGS.sellMin || 15000, rate = SETTINGS.sellRate || 7500;
  card.style.display = SETTINGS.sellEnabled ? "" : "none";
  var usd = (min / rate);
  var usdTxt = "$" + (Math.round(usd * 100) / 100).toString().replace(/\.0+$/,"").replace(/(\.\d)0$/,"$1");
  $("wd-sub").textContent = fmt(min) + " Joy Coin = " + usdTxt + " USDT · Binance / Bybit সহ ৮টি ওয়ালেটে পেমেন্ট";
  var _pf = document.getElementById("pf-wd-rate");
  if (_pf) _pf.textContent = fmt(min) + " = " + usdTxt;
  var bal = Math.max(0, S.balance || 0);
  var pct = Math.min(100, Math.floor(bal * 100 / min));
  $("wd-prog").style.width = pct + "%";
  $("wd-prog-txt").textContent = bal >= min
    ? "🎉 তুমি withdraw করতে পারো — এখনই আবেদন করো!"
    : "তোমার ব্যালান্স " + fmt(bal) + " / " + fmt(min) + " (" + pct + "%) — আর " + fmt(min - bal) + " কয়েন হলেই withdraw";
}
function renderRefHome(){
  var t = $("ref-home-title"); if (!t) return;
  var join = SETTINGS.refBonus, first = SETTINGS.refFirstTask;
  t.textContent = "👥 বন্ধু ডাকো, দুজনেই " + fmt(join) + " coin!";
  $("ref-home-sub").textContent = "বন্ধু যোগ দিলেই সে পাবে " + fmt(join)
    + ", প্রথম টাস্কে তুমিও " + fmt(first)
    + " — সঙ্গে বন্ধুর আয়ের " + SETTINGS.commissionPct + "%।";
  var count = S.refCount || 0, mile = "";
  for (var i = 0; i < MILESTONES.length; i++) {
    var need = MILESTONES[i][0], bonus = MILESTONES[i][1];
    if (claimedMs[need]) continue;
    mile = count >= need
      ? "🎉 " + need + " বন্ধু হয়েছে — " + fmt(bonus) + " coin মাইলস্টোন বোনাস নাও!"
      : "🎯 আর " + (need - count) + " জন হলেই " + fmt(bonus) + " coin মাইলস্টোন বোনাস";
    break;
  }
  $("ref-home-mile").textContent = mile;
}
function renderBalance(){ saveState();
  document.querySelectorAll('.bal-num').forEach(function(el){
    el.textContent = el.closest('.menu') ? fmt(S.balance)+' Joy Coin' : fmt(S.balance);
  });
  $('approx').textContent = fmt(Math.floor(S.balance/12));
  $('st-earned').textContent = fmt(S.earned);
  $('st-spent').textContent = fmt(S.spent);
  $('st-refs').textContent = S.refCount;
  if (typeof updateWdCard === 'function') updateWdCard();
  if (typeof renderRefHome === 'function') renderRefHome();
  $('ref-count').textContent = S.refCount;
  var rt = $('ref-today'); if (rt) rt.textContent = S.refToday || 0;
  $('ref-earned').textContent = fmt(S.refEarned);
  $('pf-tasks').textContent = S.tasksDone;
  var ps = $('pf-streak'); if (ps) ps.textContent = S.streakDay || 0;
  var active = promos.filter(function(p){return p.status==='active';}).length;
  $('pf-promos').textContent = promos.length;
  $('pf-promo-end').textContent = active + 'টি চলমান';
  var xpInLevel = S.xp % 500;
  $('xp-bar').style.width = Math.round(xpInLevel/5) + '%';
  $('xp-left').textContent = 500 - xpInLevel;
  $('lvl-num').textContent = S.level;
  document.querySelectorAll('.lvl-num').forEach(function(el){ el.textContent = S.level; });
  var left = TASKS.filter(function(t){return !t.done;}).length;
  $('task-badge').textContent = left;
  $('task-badge').style.display = left ? 'grid' : 'none';
}
function addPoints(n, title, icon, color){
  S.balance += n;
  if (n > 0) { S.earned += n; if (n <= 150) S.xp += Math.round(n/2);
    var newLevel = 5 + Math.floor(S.xp/500) - 2;
    if (newLevel > S.level) { S.level = newLevel; toast('🎉 লেভেল আপ! এখন লেভেল ' + S.level); } }
  else S.spent += -n;
  txs.unshift({icon:icon||'i-task', color:color||'#22b573', title:title, amt:n, when:'এইমাত্র'});
  renderBalance(); renderTx();
}

/* ── daily streak ── */
function renderStreak(){
  var d = (typeof SETTINGS!=='undefined'?SETTINGS.daily:25), rewards = [d,d,d,d,d,d,(typeof SETTINGS!=='undefined'?SETTINGS.dailyStreak:150)], html = '';
  for (var i=0;i<7;i++){
    var cls = i < S.streakDay-1 || (i === S.streakDay-1 && S.dailyClaimed) ? 'done'
            : i === S.streakDay-1 ? 'today' : '';
    html += '<i class="'+cls+'">দিন '+(i+1)+'<br>'+rewards[i]+'</i>';
  }
  $('streak').innerHTML = html;
  var b = $('daily-btn');
  b.disabled = S.dailyClaimed;
  b.classList.toggle('bonus-ready', !S.dailyClaimed);
  b.innerHTML = S.dailyClaimed ? '✓ নেওয়া হয়েছে' : '📺 +<span class="num">' + (typeof SETTINGS!=='undefined'?SETTINGS.daily:25) + '</span> নিন';
  var bs = $('streak-save-btn');
  if (bs) {
    var showSave = streakSaveAvailable && !S.dailyClaimed
      && (typeof SETTINGS==='undefined' || SETTINGS.streakSave);
    bs.style.display = showSave ? '' : 'none';
    if (showSave) bs.innerHTML = '🔥 ' + trText('বিজ্ঞাপন দেখে streak বাঁচাও')
      + ' (' + (S.streakDay || 0) + ' ' + trText('দিনের streak') + ')';
  }
  var b2 = $('daily2-btn');
  if (b2) {
    var show2 = S.dailyClaimed && !secondDailyClaimed
      && (typeof SETTINGS==='undefined' || SETTINGS.secondDailyEnabled);
    b2.style.display = show2 ? '' : 'none';
    if (show2) b2.innerHTML = '📺 বিজ্ঞাপন দেখে আবার +<span class="num">'
      + (typeof SETTINGS!=='undefined'?SETTINGS.secondDaily:25) + '</span> coin নাও 🎁';
  }
}
function claimSecondDaily(){
  if (!LIVE) { toast("অ্যাপটা Telegram থেকে খোলো"); return; }
  adGate("daily2", "", function(nonce, nofill, done){
    apiCall("/api/daily/second", {nonce:nonce, nofill:nofill}).then(function(d){
      done();
      if (d.ok) { secondDailyClaimed = true; renderStreak(); syncFromServer();
        haptic('success'); coinBurst();
        toast(d.ad_watched === false
          ? 'বিজ্ঞাপন নেই এখন, তাই +' + d.bonus + ' coin পেলে — বিজ্ঞাপন থাকলে +' + (d.full_bonus || SETTINGS.secondDaily) + ' পেতে 📺'
          : '🎉 দ্বিতীয় bonus +' + d.bonus + ' Joy Coin!'); }
      else toast(d.error || "হয়নি");
    }).catch(function(){ done(); toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
  });
}
function claimStreakSave(){
  if (!LIVE) { toast("অ্যাপটা Telegram থেকে খোলো"); return; }
  adGate("streak_save", "", function(nonce, nofill, done){
    apiCall("/api/streak/save", {nonce:nonce, nofill:nofill}).then(function(d){
      done();
      if (d.ok && d.saved) { streakSaveAvailable = false; renderStreak();
        haptic('success'); coinBurst(); syncFromServer();
        toast('🔥 Streak বেঁচে গেছে! এখন আজকের bonus নাও 🎁'); }
      else toast(d.error || "streak বাঁচল না");
    }).catch(function(){ done(); toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
  });
}
function renderQuest(){
  var card = $("quest-card"); if (!card) return;
  var q = questState;
  if (!LIVE || !q || !q.enabled) { card.style.display = "none"; return; }
  card.style.display = "";
  $("quest-title").textContent = "🎯 Daily quest: " + trText("আজ") + " " + q.target
    + trText("টা বিজ্ঞাপন দেখো,") + " " + q.coins + " coin " + trText("বোনাস");
  var pct = Math.min(100, Math.floor(Math.min(q.progress, q.target) * 100 / q.target));
  $("quest-prog").style.width = pct + "%";
  $("quest-sub").textContent = q.claimed
    ? "✅ " + trText("আজকের quest বোনাস নেওয়া হয়েছে — কাল আবার!")
    : Math.min(q.progress, q.target) + "/" + q.target + " " + trText("বিজ্ঞাপন দেখা হয়েছে")
      + (q.claimable ? " 🎉" : " · " + trText("আর") + " " + (q.target - q.progress) + trText("টা দেখলেই বোনাস"));
  var btn = $("quest-btn");
  btn.style.display = q.claimable ? "" : "none";
  if (q.claimable) btn.innerHTML = "🎯 +" + q.coins + " coin " + trText("বোনাস নাও");
}
function claimQuest(){
  if (!LIVE) return;
  apiCall("/api/quest/claim", {}).then(function(d){
    if (d.ok) { haptic('success'); coinBurst();
      toast('🎯 Daily quest বোনাস +' + d.coins + ' Joy Coin!'); syncFromServer(); }
    else toast(d.error || "হয়নি");
  }).catch(function(){ toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
}
function claimDaily(){
  if (LIVE) {
    adGate("daily", "", function(nonce, nofill, done){
      apiCall("/api/daily", {nonce:nonce, nofill:nofill}).then(function(d){
        done();
        if (d.ok) { S.dailyClaimed = true; renderStreak(); syncFromServer();
          haptic('success'); coinBurst();
          toast(d.ad_watched === false
            ? 'বিজ্ঞাপন নেই এখন, তাই +' + d.bonus + ' coin পেলে — বিজ্ঞাপন থাকলে +' + (d.full_bonus || SETTINGS.daily) + ' পেতে 📺'
            : '🎉 +' + d.bonus + ' Joy Coin! কাল আবার +' + SETTINGS.daily + ' coin — বন্ধু ডাকলে দুজনেই +' + SETTINGS.refBonus + ' 👥'); }
        else toast(d.error || "হয়নি");
      }).catch(function(){ done(); toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
    });
    return;
  }
  if (S.dailyClaimed) return;
  S.dailyClaimed = true;
  addPoints(SETTINGS.daily, 'দৈনিক বোনাস', 'i-gift', '#f5a623');
  renderStreak(); haptic('success');
  toast('+' + SETTINGS.daily + ' Joy Coin যোগ হয়েছে');
}

/* ── tasks ── */
function taskRow(t){
  var btn = t.done
    ? '<span class="pill green">✓ সম্পন্ন</span>'
    : '<button class="btn btn-soft" style="padding:8px 16px;min-height:40px" onclick="openTask('+t.id+')">করুন</button>';
  return '<div class="row-card">'
    + '<span class="ic" style="background:'+t.color+'"><svg class="icn"><use href="#'+t.icon+'"/></svg></span>'
    + '<div class="grow"><b>'+esc(t.title)+'</b><p>'+esc(t.desc)+' · বাকি <span class="num">'+fmt(t.left)+'</span>টি</p></div>'
    + '<div style="text-align:right"><div class="reward"><span class="coin" style="width:19px;height:19px;font-size:10px">J</span><span class="num">+'+t.reward+'</span></div>'
    + '<div style="margin-top:5px">'+btn+'</div></div></div>';
}
function sortTasks(list){
  return list.slice().sort(function(a,b){
    return ((a.done?1:0) - (b.done?1:0)) || (b.reward - a.reward) || (b.left - a.left);
  });
}

function emptyTasksHtml(msg){
  return '<div class="empty" style="padding:22px 12px">'
    + '<div style="font-size:34px">🎁</div><b>' + msg + '</b>'
    + '<p style="margin:8px 0 14px">তবুও আজ কয়েন আয় করা যাবে:</p>'
    + '<div style="display:flex;flex-wrap:wrap;gap:8px;justify-content:center">'
    + '<button class="btn btn-soft" onclick="go(\'home\');watchRewardAd()">📺 বিজ্ঞাপন দেখে +' + SETTINGS.adCoins + '</button>'
    + '<button class="btn btn-soft" onclick="go(\'home\')">🎁 দৈনিক বোনাস</button>'
    + '<button class="btn btn-soft" onclick="go(\'wallet\')">🎡 লাকি স্পিন</button>'
    + '<button class="btn btn-soft" onclick="go(\'friends\')">👥 বন্ধু ডাকুন +' + SETTINGS.refBonus + '</button>'
    + '</div></div>';
}
function renderTasks(){
  var list = sortTasks(TASKS.filter(function(t){ return taskFilter==='all' || t.cat===taskFilter; }));
  if (taskFilter==='all' && list.length) {
    var groups = [['channel','📣 চ্যানেল / গ্রুপ জয়েন'],['post','👀 পোস্ট ভিউ / রিঅ্যাকশন'],['bot','🤖 বট স্টার্ট'],['special','🎁 বিশেষ']];
    $('task-list').innerHTML = groups.map(function(g){
      var items = list.filter(function(t){ return t.cat===g[0]; });
      return items.length ? '<h3 style="margin:16px 0 8px">'+g[1]+' ('+items.length+')</h3>' + items.map(taskRow).join('') : '';
    }).join('') || list.map(taskRow).join('');
  } else {
    $('task-list').innerHTML = list.length ? list.map(taskRow).join('')
      : emptyTasksHtml('এই ধরনের টাস্ক এখন নেই');
  }
  $('home-tasks').innerHTML = sortTasks(TASKS.filter(function(t){return !t.done;})).slice(0,3).map(taskRow).join('')
    || emptyTasksHtml('আজকের সব টাস্ক শেষ — কাল আবার আসুন');
  renderBalance();
}
$('task-chips').addEventListener('click', function(e){
  var b = e.target.closest('.chip'); if(!b) return;
  document.querySelectorAll('#task-chips .chip').forEach(function(c){ c.classList.toggle('on', c===b); });
  taskFilter = b.dataset.f; renderTasks();
});

/* ── sheet / modal ── */
function openSheet(html){ $('sheet-body').innerHTML = html; $('overlay').classList.add('on'); }
function closeSheet(){ $('overlay').classList.remove('on'); }
function sheetBtns(primary, onclick, closeOnclick){
  return '<button class="btn btn-blue" style="margin-top:16px" onclick="'+onclick+'">'+primary+'</button>'
       + '<button class="btn" style="width:100%;color:var(--muted)" onclick="'+(closeOnclick || 'closeSheet()')+'">বন্ধ করুন</button>';
}
function openTask(id){
  var t = TASKS.find(function(x){return x.id===id;}); if(!t || t.done) return;
  if (t.quiz) return openQuiz(t);
  var verb = t.cat==='channel' ? 'চ্যানেল খুলুন' : t.cat==='bot' ? 'বট খুলুন' : 'পোস্ট খুলুন';
  var step2 = t.timer ? 'কমপক্ষে '+t.timer+' সেকেন্ড দেখুন, তারপর ফিরে এসে যাচাই করুন'
    : t.cat==='channel' ? 'চ্যানেলে যোগ দিন (Subscribe), তারপর ফিরে এসে যাচাই করুন'
    : t.cat==='bot' ? 'বটে Start চাপুন, তারপর ফিরে এসে যাচাই করুন'
    : 'পোস্টে রিঅ্যাকশন দিন, তারপর ফিরে এসে যাচাই করুন';
  var holdNote = t.cat==='channel' ? '<p style="background:var(--gold-soft,#fff4d6);border-radius:10px;padding:10px 12px"><b>⚠️ কমপক্ষে ৫ দিন</b> এই চ্যানেলে থাকতে হবে। ৫ দিনের আগে লিভ নিলে এই টাস্কের Joy Coin কেটে নেওয়া হবে; ৫ দিন পার হলে ইচ্ছামতো লিভ নিতে পারবেন।</p>' : '';
  openSheet('<h3>'+esc(t.title)+'</h3><p>'+esc(t.desc)+' — সম্পন্ন হলে <b class="num">+'+t.reward+'</b> Joy Coin পাবেন।</p>' + holdNote
    + '<div class="steps"><div class="step"><i>1</i><span>নিচের বোতামে '+verb+'</span></div>'
    + '<div class="step"><i>2</i><span>'+step2+'</span></div>'
    + '<div class="step"><i>3</i><span>যাচাই সফল হলেই Joy Coin ব্যালান্সে যোগ হবে</span></div></div>'
    + '<div id="task-action"><a class="btn btn-blue" href="' + (t.link || 'https://t.me/telegram') + '" target="_blank" rel="noopener" onclick="taskOpened('+t.id+')"><svg class="icn"><use href="#i-send"/></svg>'+verb+'</a>'
    + '<button class="btn" style="width:100%;color:var(--muted)" onclick="closeSheet()">পরে করব</button></div>');
}
function taskOpened(id){
  var t = TASKS.find(function(x){return x.id===id;});
  var wait = t.timer ? Math.min(t.timer, 6) : 3;
  var box = $('task-action'); if(!box) return;
  box.innerHTML = '<button class="btn btn-blue" id="verify-btn" disabled><span class="spin"></span>অপেক্ষা করুন… <span class="num" id="cd">'+wait+'</span>সে</button>';
  var iv = setInterval(function(){
    wait--;
    var cd = $('cd'); if(!cd){ clearInterval(iv); return; }
    if (wait > 0) { cd.textContent = wait; return; }
    clearInterval(iv);
    box.innerHTML = '<button class="btn btn-blue" onclick="verifyTask('+t.id+')"><svg class="icn"><use href="#i-check"/></svg>যাচাই করুন</button>';
  }, 1000);
}
function verifyTask(id){
  var t = TASKS.find(function(x){return x.id===id;});
  var box = $('task-action');
  box.innerHTML = '<button class="btn btn-blue" disabled><span class="spin"></span>যাচাই হচ্ছে…</button>';
  if (LIVE) {
    apiCall("/api/tasks/complete", {task_id:id}).then(function(d){
      if (!d.ok) { toast(d.error || "যাচাই হয়নি"); closeSheet(); return; }
      t.done = true; S.tasksDone++; S.balance += d.reward; S.earned += d.reward; renderBalance(); saveState();
      if (d.note) toast(d.note);
      syncFromServer(); renderTasks(); haptic('success');
      openSheet('<div style="text-align:center;padding:8px 0"><h3>🎉 +' + d.reward + ' Joy Coin!</h3><p>ব্যালান্সে যোগ হয়েছে।</p></div>'
        + (d.double_available ? '<button class="btn btn-blue bonus-ready" style="width:100%;margin-top:12px" onclick="doubleTask(' + id + ')">✖️2 ' + trText('বিজ্ঞাপন দেখে আরও') + ' +' + d.double_coins + ' coin</button>' : '')
        + sheetBtns('ঠিক আছে', 'closeSheet();showInterstitial()', 'closeSheet();showInterstitial()'));
    }).catch(function(){ toast("সার্ভারে পৌঁছানো যাচ্ছে না"); closeSheet(); });
    return;
  }
  setTimeout(function(){
    t.done = true; t.left = Math.max(0, t.left-1); S.tasksDone++;
    addPoints(t.reward, 'টাস্ক সম্পন্ন — ' + t.title, t.icon, t.color);
    renderTasks(); haptic('success');
    openSheet('<div style="text-align:center;padding:8px 0">'
      + '<div style="width:66px;height:66px;border-radius:50%;background:var(--green-soft);color:var(--green);display:grid;place-items:center;margin:0 auto 12px"><svg class="icn" style="width:32px;height:32px"><use href="#i-check"/></svg></div>'
      + '<h3>টাস্ক সম্পন্ন!</h3><p><b class="num" style="font-size:20px;color:#b97a06">+'+t.reward+' Joy Coin</b><br>নতুন ব্যালান্স: <span class="num">'+fmt(S.balance)+'</span> Joy Coin</p></div>'
      + sheetBtns('আরও টাস্ক করুন', "closeSheet();go('tasks')"));
  }, 1400);
}
function doubleTask(id){
  if (!LIVE) return;
  adGate("task_double", String(id), function(nonce, nofill, done){
    apiCall("/api/tasks/double", {task_id:id, nonce:nonce, nofill:nofill}).then(function(d){
      done();
      if (d.ok && d.doubled) { haptic('success'); coinBurst(); syncFromServer();
        openSheet('<div style="text-align:center;padding:8px 0"><h3>✖️2 +' + d.coins + ' Joy Coin!</h3><p>Task-এর coin দ্বিগুণ হয়ে গেছে 🎉</p></div>'
          + sheetBtns('ঠিক আছে', 'closeSheet();showInterstitial()', 'closeSheet();showInterstitial()')); }
      else toast(d.error || "দ্বিগুণ হয়নি");
    }).catch(function(){ done(); toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
  });
}
function openQuiz(t){
  openSheet('<h3>দৈনিক কুইজ</h3><p>সঠিক উত্তর দিলে <b class="num">+'+t.reward+'</b> Joy Coin।</p>'
    + '<p style="color:var(--ink);font-weight:600">Telegram Mini App কোন প্রযুক্তিতে তৈরি হয়?</p>'
    + ['শুধু Python দিয়ে','HTML, CSS ও JavaScript দিয়ে','শুধু C++ দিয়ে'].map(function(o,i){
        return '<button class="quiz-opt" onclick="answerQuiz(this,'+i+','+t.id+')">'+o+'</button>';
      }).join('')
    + '<button class="btn" style="width:100%;color:var(--muted);margin-top:8px" onclick="closeSheet()">পরে করব</button>');
}
function answerQuiz(btn, i, id){
  var t = TASKS.find(function(x){return x.id===id;});
  if (i !== 1) { btn.classList.add('wrong'); haptic('error'); toast('ভুল উত্তর — আবার চেষ্টা করুন'); return; }
  btn.classList.add('right');
  if (LIVE) {  // লাইভে সার্ভারেই কয়েন যোগ হবে
    apiCall("/api/tasks/complete", {task_id:id}).then(function(d){
      if (!d.ok) { toast(d.error || "হয়নি"); closeSheet(); return; }
      t.done = true; S.tasksDone++; renderTasks(); haptic('success'); syncFromServer();
      openSheet('<div style="text-align:center;padding:8px 0"><h3>🎉 সঠিক! +' + d.reward + ' Joy Coin!</h3><p>ব্যালান্সে যোগ হয়েছে।</p></div>'
        + (d.double_available ? '<button class="btn btn-blue bonus-ready" style="width:100%;margin-top:12px" onclick="doubleTask(' + id + ')">✖️2 ' + trText('বিজ্ঞাপন দেখে আরও') + ' +' + d.double_coins + ' coin</button>' : '')
        + sheetBtns('ঠিক আছে', 'closeSheet();showInterstitial()', 'closeSheet();showInterstitial()'));
    }).catch(function(){ toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
    return;
  }
  t.done = true; S.tasksDone++;
  setTimeout(function(){
    addPoints(t.reward, 'দৈনিক কুইজ — সঠিক উত্তর', 'i-star', '#f5a623');
    renderTasks(); haptic('success'); closeSheet();
    toast('সঠিক! +'+t.reward+' Joy Coin যোগ হয়েছে');
  }, 650);
}

/* ── promote ── */
function renderPromoTypes(){
  $('promo-types').innerHTML = PROMO_TYPES.map(function(p){
    return '<button class="type'+(p.id===promoType.id?' on':'')+'" onclick="pickType(\''+p.id+'\')">'
      + '<span style="color:'+p.color+'"><svg class="icn"><use href="#'+p.icon+'"/></svg></span>'
      + p.name + '<small class="num">'+p.price+' Joy Coin / '+p.unit+'</small></button>';
  }).join('');
}
function pickType(id){
  promoType = PROMO_TYPES.find(function(p){return p.id===id;});
  var q = $('promo-qty');
  q.min = promoType.min; q.step = 1;
  var qn = $('promo-qty-num'); if (qn) { qn.min = promoType.min; }
  if (+q.value < promoType.min) q.value = Math.max(promoType.min, 100);
  $('qty-min').textContent = fmt(promoType.min);
  renderPromoTypes(); calcPromo();
}
function unitReward(){
  return Math.max(promoType.reward, +($('bot-reward').value || promoType.reward));
}
function unitPrice(){
  return unitReward() + promoType.margin;
}
function calcPromo(){
  $('bot-reward-box').style.display = 'block';
  var br = $('bot-reward');
  if (+br.value < promoType.reward || br.dataset.type !== promoType.id) {
    br.value = promoType.reward; br.min = promoType.reward; br.dataset.type = promoType.id;
  }
  var qty = +$('promo-qty').value;
  var qn2 = $('promo-qty-num');
  if (qn2 && document.activeElement !== qn2) qn2.value = qty;
  $('qty-num').textContent = fmt(qty);
  $('qty-unit').textContent = promoType.unit;
  $('per-unit').textContent = 'প্রতি ' + promoType.unit + 'ে ' + unitPrice() + ' Joy Coin';
  $('promo-cost').textContent = fmt(qty * unitPrice());
}
$('promo-qty').addEventListener('input', calcPromo);
$('promo-qty-num').addEventListener('input', function(){
  var v = parseInt(this.value, 10);
  if (isNaN(v)) return;
  v = Math.max(promoType.min, Math.min(20000, v));
  $('promo-qty').value = v;
  calcPromo();
});
$('promo-qty-num').addEventListener('change', function(){
  var v = parseInt(this.value, 10);
  if (isNaN(v)) v = promoType.min;
  v = Math.max(promoType.min, Math.min(20000, v));
  this.value = v; $('promo-qty').value = v; calcPromo();
});
function goWithdraw(){
  go('wallet');
  setTimeout(function(){
    var el = document.getElementById('withdraw-anchor');
    if (el) el.scrollIntoView({behavior:'smooth', block:'start'});
  }, 80);
}
$('bot-reward').addEventListener('input', calcPromo);
function createPromo(){
  var link = $('promo-link').value.trim();
  var qty = +$('promo-qty').value, cost = qty * unitPrice();
  var err = $('promo-err');
  if (!/^(@[\w]{4,}|https?:\/\/t\.me\/[\w/]+)$/.test(link)) {
    err.textContent = 'সঠিক লিংক দিন — যেমন @yourchannel বা https://t.me/yourchannel'; haptic('error'); return;
  }
  if (cost > S.balance) {
    err.textContent = 'ব্যালান্স কম — আরও ' + fmt(cost - S.balance) + ' Joy Coin লাগবে। টাস্ক করুন বা টপ-আপ করুন।';
    haptic('error'); return;
  }
  err.textContent = '';
  if (LIVE) {
    var full = link.charAt(0) === '@' ? 'https://t.me/' + link.slice(1) : link;
    var typeMap = {group:'join'};
    apiCall("/api/campaigns", {type:typeMap[promoType.id] || promoType.id, link:full, qty:qty, reward: unitReward()})
      .then(function(d){
        if (!d.ok) { err.textContent = d.error || "হয়নি"; haptic('error'); return; }
        $('promo-link').value = ''; syncFromServer(); haptic('success');
        openSheet('<div style="text-align:center;padding:8px 0"><h3>প্রমোশন জমা হয়েছে!</h3>'
          + '<p>টাস্ক চালু হয়ে গেছে — এখনই টাস্ক তালিকায় দেখাচ্ছে।</p></div>'
          + sheetBtns('ঠিক আছে', 'closeSheet();showInterstitial()', 'closeSheet();showInterstitial()'));
      }).catch(function(){ err.textContent = "সার্ভারে পৌঁছানো যাচ্ছে না"; });
    return;
  }
  promos.unshift({id:Date.now(), type:promoType.id, target:link.replace('https://',''), qty:qty, done:0, price:promoType.price, status:'active'});
  addPoints(-cost, 'প্রমোশন — ' + link, 'i-mega', '#7c5cff');
  $('promo-link').value = '';
  renderPromos(); haptic('success');
  openSheet('<div style="text-align:center;padding:8px 0">'
    + '<div style="width:66px;height:66px;border-radius:50%;background:var(--violet-soft);color:var(--violet);display:grid;place-items:center;margin:0 auto 12px"><svg class="icn" style="width:30px;height:30px"><use href="#i-mega"/></svg></div>'
    + '<h3>প্রমোশন চালু হয়েছে!</h3><p><b>'+esc(link)+'</b><br><span class="num">'+fmt(qty)+'</span> '+promoType.unit+' · খরচ <span class="num">'+fmt(cost)+'</span> Joy Coin<br>এটি এখন অন্য ব্যবহারকারীদের টাস্ক তালিকায় দেখাচ্ছে।</p></div>'
    + sheetBtns('অগ্রগতি দেখুন', 'closeSheet()'));
}
function promoRow(p, compact){
  var t = PROMO_TYPES.find(function(x){return x.id===p.type;});
  var pct = Math.min(100, Math.round(p.done/p.qty*100));
  var pill = p.status==='active' ? '<span class="pill green">চলমান</span>'
    : p.status==='paused' ? '<span class="pill gold">থামানো</span>'
    : p.status==='done' ? '<span class="pill blue">সম্পন্ন</span>' : '<span class="pill red">বাতিল</span>';
  var actions = '';
  if (!compact && (p.status==='active' || p.status==='paused')) {
    actions = '<div style="display:flex;gap:8px;margin-top:11px">'
      + (p.status==='active'
          ? '<button class="btn btn-soft" style="flex:1;min-height:40px" onclick="promoAction('+p.id+',\'pause\')">থামান</button>'
          : '<button class="btn btn-soft" style="flex:1;min-height:40px" onclick="promoAction('+p.id+',\'resume\')">আবার চালু</button>')
      + '<button class="btn" style="flex:1;min-height:40px;background:var(--red-soft);color:var(--red)" onclick="promoAction('+p.id+',\'cancel\')">বাতিল ও ফেরত</button></div>';
  }
  return '<div class="card" style="padding:14px 16px">'
    + '<div style="display:flex;align-items:center;gap:11px">'
    + '<span class="ic" style="width:42px;height:42px;border-radius:12px;display:grid;place-items:center;color:#fff;background:'+t.color+'"><svg class="icn"><use href="#'+t.icon+'"/></svg></span>'
    + '<div style="flex:1;min-width:0"><b style="display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">'+esc(p.target)+'</b>'
    + '<span class="note">'+t.name+' · <span class="num">'+fmt(p.done)+' / '+fmt(p.qty)+'</span> '+t.unit+'</span></div>' + pill + '</div>'
    + '<div class="bar"><i style="width:'+pct+'%"></i></div>'
    + '<div class="note" style="margin-top:6px"><span class="num">'+pct+'%</span> সম্পন্ন'
    + (p.status==='active' ? ' · বাকি <span class="num">'+fmt(p.qty-p.done)+'</span> '+t.unit : '') + '</div>'
    + actions + '</div>';
}
function renderPromos(){
  $('my-promos').innerHTML = promos.length ? promos.map(function(p){return promoRow(p,false);}).join('')
    : '<div class="empty">এখনো কোনো প্রমোশন নেই</div>';
  var act = promos.filter(function(p){return p.status==='active';}).slice(0,2);
  $('home-promos').innerHTML = act.length ? act.map(function(p){return promoRow(p,true);}).join('')
    : '<div class="empty">কোনো চলমান প্রমোশন নেই</div>';
  renderBalance();
}
function promoAction(id, act){
  var p = promos.find(function(x){return x.id===id;}); if(!p) return;
  if (LIVE) {  // লাইভে সার্ভারেই pause/resume/cancel হবে
    var serverAct = act === 'cancel' ? 'cancel' : 'pause';  // pause টগল করে
    apiCall("/api/campaigns/action", {campaign_id:id, action:serverAct}).then(function(d){
      if (!d.ok) { toast(d.error || "হয়নি"); return; }
      toast(act==='cancel' ? (fmt(d.refund||0) + ' Joy Coin ফেরত পেয়েছেন')
            : act==='pause' ? 'প্রমোশন থামানো হয়েছে' : 'প্রমোশন আবার চালু হয়েছে');
      haptic('success'); syncFromServer();
    }).catch(function(){ toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
    return;
  }
  if (act==='pause') { p.status='paused'; toast('প্রমোশন থামানো হয়েছে'); }
  if (act==='resume') { p.status='active'; toast('প্রমোশন আবার চালু হয়েছে'); }
  if (act==='cancel') {
    var refund = (p.qty - p.done) * p.price;
    p.status='cancelled';
    if (refund > 0) addPoints(refund, 'প্রমোশন বাতিল — ফেরত ('+p.target+')', 'i-wallet', '#f5a623');
    toast(fmt(refund) + ' Joy Coin ফেরত পেয়েছেন');
  }
  renderPromos(); haptic('success');
}
/* live progress simulation */
setInterval(function(){
  if (typeof LIVE !== 'undefined' && LIVE) return;  // লাইভে আসল অগ্রগতি সার্ভার থেকে
  var changed = false;
  promos.forEach(function(p){
    if (p.status !== 'active') return;
    var step = Math.max(1, Math.round(p.qty * (0.004 + Math.random()*0.01)));
    p.done = Math.min(p.qty, p.done + step); changed = true;
    if (p.done >= p.qty) { p.status='done'; toast('✅ প্রমোশন সম্পন্ন: ' + p.target); haptic('success'); }
  });
  if (changed) renderPromos();
}, 4000);

/* ── channel verification ── */
function renderVerified(){
  $('verified-list').innerHTML = S.verified.map(function(c){
    return '<div class="row-card" style="box-shadow:none"><span class="ic" style="background:#22b573;width:40px;height:40px"><svg class="icn"><use href="#i-shield"/></svg></span>'
      + '<div class="grow"><b>'+esc(c)+'</b><p>যাচাইকৃত · অটো-যাচাই চালু</p></div><span class="pill green">✓ যাচাইকৃত</span></div>';
  }).join('');
}
function verifyChannel(){
  var v = $('verify-input').value.trim();
  if (!/^@[\w]{4,}$/.test(v)) { toast('সঠিক ইউজারনেম দিন — যেমন @yourchannel'); haptic('error'); return; }
  if (S.verified.indexOf(v) > -1) { toast('এই চ্যানেল ইতিমধ্যে যাচাইকৃত'); return; }
  toast('বট অ্যাডমিন আছে কিনা যাচাই হচ্ছে…');
  if (LIVE) {
    apiCall("/api/verify-channel", {username:v}).then(function(d){
      if (!d.ok) { toast(d.error || "যাচাই হয়নি"); haptic('error'); return; }
      S.verified.push(v); $('verify-input').value = '';
      renderVerified(); haptic('success');
      toast(v + ' যাচাই সম্পন্ন হয়েছে ✅');
    }).catch(function(){ toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
    return;
  }
  setTimeout(function(){
    S.verified.push(v); $('verify-input').value = '';
    renderVerified(); haptic('success');
    toast(v + ' যাচাই সম্পন্ন হয়েছে');
  }, 1300);
}

/* ── wallet ── */
function renderPacks(){
  $('packs').innerHTML = PACKS.map(function(p,i){
    return '<button class="pack" onclick="buyPack('+i+')">'
      + (p.tag ? '<span class="tag">'+p.tag+'</span>' : '')
      + '<b class="num"><span class="coin">J</span>'+fmt(p.pts)+'</b>'
      + '<span>প্রতি Joy Coin '+(p.stars/p.pts).toFixed(3)+' Stars</span>'
      + '<div class="price num">⭐ '+fmt(p.stars)+' Stars</div></button>';
  }).join('');
}
function buyPack(i){
  var p = PACKS[i];
  openSheet('<h3>টপ-আপ নিশ্চিত করুন</h3>'
    + '<p><b class="num" style="font-size:19px;color:var(--ink)">'+fmt(p.pts)+' Joy Coin</b> · ⭐ <span class="num">'+fmt(p.stars)+'</span> Telegram Stars</p>'
    + '<p>পেমেন্ট Telegram-এর নিজস্ব Stars পেমেন্ট স্ক্রিনে সম্পন্ন হবে।</p>'
    + sheetBtns('⭐ '+fmt(p.stars)+' Stars দিয়ে কিনুন', 'confirmPack('+i+')'));
}
function confirmPack(i){
  var p = PACKS[i];
  if (LIVE) {
    apiCall("/api/stars/invoice", {stars:p.stars}).then(function(d){
      if (!d.ok) { toast(d.error || "ইনভয়েস বানানো যায়নি"); return; }
      closeSheet();
      tg.openInvoice(d.invoice_link, function(status){
        if (status === "paid") { toast("✅ পেমেন্ট হয়েছে, Joy Coin যোগ হচ্ছে…");
          setTimeout(syncFromServer, 1500); }
        else if (status === "cancelled") toast("পেমেন্ট বাতিল হয়েছে");
      });
    }).catch(function(){ toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
    return;
  }
  addPoints(p.pts, 'টপ-আপ — ' + fmt(p.pts) + ' Joy Coin', 'i-star', '#f5a623');
  closeSheet(); haptic('success');
  toast('+' + fmt(p.pts) + ' Joy Coin যোগ হয়েছে');
}
function renderTx(){
  $('tx-list').innerHTML = txs.slice(0,12).map(function(t){
    var pos = t.amt > 0;
    return '<div class="row-card"><span class="ic" style="background:'+t.color+'"><svg class="icn"><use href="#'+t.icon+'"/></svg></span>'
      + '<div class="grow"><b>'+esc(t.title)+'</b><p>'+t.when+'</p></div>'
      + '<b class="num" style="color:'+(pos?'var(--green)':'var(--red)')+'">'+(pos?'+':'−')+fmt(Math.abs(t.amt))+' Joy Coin</b></div>';
  }).join('');
}

/* ── sell Joy Coin (English) ── */
var SELL = {wallet:{provider:"",network:"",address:"",saved:false}, sales:[],
  providers:["Binance","Bybit","OKX","KuCoin","MEXC","Bitget","Trust Wallet","MetaMask"],
  provider:"Binance"};
function sellRate(){ return Math.max(1, SETTINGS.sellRate || 7500); }
function renderSell(){
  var card = $("sell-card"); if (!card) return;
  var rate = sellRate(), min = SETTINGS.sellMin || 15000;
  $("sell-rate").textContent = fmt(min) + " Joy Coin = $" + (min / rate).toFixed(2);
  $("sell-note").textContent = SETTINGS.sellEnabled
    ? "Withdraw your Joy Coin as USDT. Minimum " + fmt(min) + " Joy Coin. Payment is sent in USDT to your saved wallet after admin approval. Coins are held while your request is pending."
    : "Withdrawals are currently closed. Please try again later.";
  $("sell-amount").placeholder = String(min);
  $("sell-btn").disabled = !SETTINGS.sellEnabled;
  var pc = $("sell-providers");
  if (!pc.children.length) {
    pc.innerHTML = SELL.providers.map(function(pr){
      return '<button class="chip' + (pr === SELL.provider ? ' on' : '')
        + '" onclick="pickSellProvider(\'' + pr + '\')">' + pr + '</button>';
    }).join("");
  } else {
    Array.prototype.forEach.call(pc.children, function(ch){
      ch.classList.toggle("on", ch.textContent === SELL.provider);
    });
  }
  var sv = $("sell-saved");
  if (SELL.wallet && SELL.wallet.saved) {
    sv.innerHTML = "✅ Saved wallet: <b>" + esc(SELL.wallet.provider) + " · "
      + esc(SELL.wallet.network) + "</b><br><span class=\"num\" style=\"word-break:break-all\">"
      + esc(SELL.wallet.address) + "</span>";
    if (!$("sell-address").value) $("sell-address").value = SELL.wallet.address;
    if (SELL.wallet.network) $("sell-network").value = SELL.wallet.network;
  } else {
    sv.textContent = "No wallet saved yet — save your payout wallet first.";
  }
  var stNames = {pending:"⏳ Pending", paid:"✅ Paid", rejected:"↩️ Refunded"};
  $("sell-list").innerHTML = (SELL.sales && SELL.sales.length)
    ? '<label class="f">My withdrawal requests</label>' + SELL.sales.map(function(x){
        return '<div class="row-card" style="box-shadow:none;margin-bottom:9px"><div class="grow"><b>#'
          + x.id + ' · ' + fmt(x.coins) + ' Joy Coin = $' + (x.usd_cents/100).toFixed(2) + '</b>'
          + '<p>' + esc(x.provider) + ' · ' + esc(x.network) + ' · '
          + new Date(x.created*1000).toLocaleString() + '</p></div>'
          + '<span class="pill ' + (x.status === "paid" ? "green" : x.status === "pending" ? "gold" : "red")
          + '">' + (stNames[x.status] || x.status) + '</span></div>';
      }).join("")
    : "";
  sellCalc();
}
function pickSellProvider(pr){ SELL.provider = pr; renderSell(); }
function sellCalc(){
  var el = $("sell-usd"); if (!el) return;
  var amt = parseInt(($("sell-amount") || {}).value) || 0;
  el.innerHTML = "You will receive: <b class=\"num\">$"
    + (amt / sellRate()).toFixed(2) + "</b>";
}
function savePayoutWallet(){
  if (!LIVE) { toast("Open the app from the Telegram bot first."); return; }
  var address = $("sell-address").value.trim();
  if (!address) { toast("Paste your wallet address first."); return; }
  apiCall("/api/wallet/save", {provider:SELL.provider,
    network:$("sell-network").value, address:address}).then(function(d){
    if (!d.ok) { toast(d.error || "Could not save wallet."); return; }
    SELL.wallet = d.wallet; haptic("success");
    toast("✅ Wallet saved"); renderSell();
  }).catch(function(){ toast("Network error. Please try again."); });
}
function submitSell(){
  if (!LIVE) { toast("Open the app from the Telegram bot first."); return; }
  var amt = parseInt($("sell-amount").value) || 0;
  var min = SETTINGS.sellMin || 15000;
  if (amt < min) { toast("Minimum withdrawal is " + fmt(min) + " Joy Coin."); return; }
  if (!SELL.wallet || !SELL.wallet.saved) { toast("Please save your payout wallet first."); return; }
  if (!confirm("Withdraw " + fmt(amt) + " Joy Coin for $" + (amt / sellRate()).toFixed(2)
      + "? Coins will be held until the admin pays.")) return;
  $("sell-btn").disabled = true;
  apiCall("/api/sell", {coins:amt}).then(function(d){
    $("sell-btn").disabled = false;
    if (!d.ok) { toast(d.error || "Withdrawal request failed."); return; }
    haptic("success");
    $("sell-amount").value = "";
    syncFromServer();
    openSheet('<div style="text-align:center;padding:8px 0"><h3>✅ Withdrawal request #' + d.sale_id + ' sent</h3>'
      + '<p>$' + Number(d.usd).toFixed(2) + ' USDT — admin approval-এর পর তোমার wallet-এ পাঠানো হবে।</p></div>'
      + sheetBtns('ঠিক আছে', 'closeSheet();showInterstitial()', 'closeSheet();showInterstitial()'));
  }).catch(function(){ $("sell-btn").disabled = false;
    toast("Network error. Please try again."); });
}

/* ── friends / referral ── */
function renderRefs(){
  if (!refs.length) { $('ref-list').innerHTML = '<div class="empty">এখনো কোনো বন্ধু যোগ দেয়নি — লিংকটা শেয়ার করো</div>'; return; }
  $('ref-list').innerHTML = refs.map(function(r){
    return '<div class="row-card"><span class="ic" style="background:'+r.color+'">'+esc(r.name[0])+'</span>'
      + '<div class="grow"><b>'+esc(r.name)+'</b><p>'+esc(r.user)+' · '+r.when+' যোগ দিয়েছে</p></div>'
      + '<div style="text-align:right"><span class="note">বন্ধুর মোট আয়</span><div class="reward num">'+fmt(r.earned)+' Joy Coin</div></div></div>';
  }).join('');
}
function copyRef(){
  var link = $('ref-link').value;
  function done(){ toast('রেফারেল লিংক কপি হয়েছে'); haptic('success'); }
  if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(link).then(done, done);
  else { $('ref-link').select(); try{ document.execCommand('copy'); }catch(e){} done(); }
}
function openRefShare(){
  var url = 'https://t.me/share/url?url=' + encodeURIComponent($('ref-link').value)
    + '&text=' + encodeURIComponent('🎁 আমার লিংকে JoyGram-এ যোগ দিলেই তুমি পাবে '
      + SETTINGS.refBonus + ' Joy Coin বোনাস! টাস্ক আর বিজ্ঞাপন দেখে coin জমাও — '
      + fmt(SETTINGS.sellMin) + ' coin হলেই USDT withdraw 💸');
  if (tg && tg.openTelegramLink) { try { tg.openTelegramLink(url); return; } catch(e){} }
  window.open(url, '_blank');
}
function shareRef(){
  // Referral share-এ ক্লিক করলে আগে interstitial বিজ্ঞাপন, তারপর share।
  // সব interstitial-এর shared cooldown (default ৩ মিনিট) মানে;
  // বিজ্ঞাপন না থাকলে সঙ্গে সঙ্গে share খুলবে — user আটকাবে না।
  showInterstitial(openRefShare);
}
function renderAdWatch(aw){
  var card = $("adwatch-card"); if (!card) return;
  if (!aw || !aw.enabled) { card.style.display = "none"; return; }
  card.style.display = "";
  var prizes = aw.prizes || [1000,500,300];
  var mins = aw.min_ads || [100,50,30];
  $("adwatch-title").textContent = "📺 এই সপ্তাহে সবচেয়ে বেশি বিজ্ঞাপন দেখে জেতো "
    + fmt(prizes[0]) + " coin!";
  var left = Math.max(0, (aw.ends_at || 0) - Math.floor(Date.now()/1000));
  var d = Math.floor(left/86400), h = Math.floor((left%86400)/3600);
  $("adwatch-sub").textContent = "🥇 " + fmt(prizes[0]) + " coin (কমপক্ষে " + fmt(mins[0]) + " বিজ্ঞাপন)"
    + " · 🥈 " + fmt(prizes[1]) + " (কমপক্ষে " + fmt(mins[1]) + ")"
    + " · 🥉 " + fmt(prizes[2]) + " (কমপক্ষে " + fmt(mins[2]) + ")"
    + " — সপ্তাহ শেষ হতে বাকি " + d + " দিন " + h + " ঘণ্টা";
  var medals = ["🥇","🥈","🥉"];
  $("adwatch-top").innerHTML = (aw.top && aw.top.length)
    ? aw.top.map(function(r,i){
        return '<div class="row-card" style="box-shadow:none;margin-bottom:8px'
          + (r.me ? ';border:1.5px solid var(--blue)' : '') + '">'
          + '<div class="grow"><b>' + medals[i] + ' ' + esc(r.name || "ইউজার")
          + (r.me ? ' (তুমি)' : '') + '</b><p>' + fmt(r.ads) + 'টা বিজ্ঞাপন এই সপ্তাহে'
          + (r.eligible ? ' ✅ শর্ত পূরণ' : ' — শর্ত ' + fmt(r.min_ads) + 'টা, বাকি ' + fmt(r.min_ads - r.ads) + 'টা')
          + '</p></div>'
          + '<b class="num">🪙 ' + fmt(r.prize) + '</b></div>';
      }).join("")
    : '<div class="empty">এখনো কেউ বিজ্ঞাপন দেখেনি — প্রথম হয়ে যাও! 🚀</div>';
  var my = aw.my || {};
  var nextMin = null, nextRank = 0;
  for (var i=2;i>=0;i--) { if ((my.week_ads||0) < mins[i]) { nextMin = mins[i]; nextRank = i+1; break; } }
  $("adwatch-my").textContent = my.week_ads
    ? "তুমি এই সপ্তাহে " + fmt(my.week_ads) + "টা বিজ্ঞাপন দেখেছ (আজ " + fmt(my.today_ads)
      + "টা) — অবস্থান #" + my.rank
      + (nextMin ? " · " + nextRank + "য় পুরস্কারের শর্ত " + fmt(nextMin) + "টা, আর " + fmt(nextMin - my.week_ads) + "টা দেখলেই শর্ত পূরণ!"
                 : " 🎉 সব শর্ত পূরণ — পুরস্কারের দৌড়ে আছ!")
    : "তুমি এই সপ্তাহে এখনো বিজ্ঞাপন দেখোনি — ৩য় পুরস্কারের শর্ত মাত্র " + fmt(mins[2]) + "টা, শুরু করো!";
}
function renderLeaders(){
  if (!leaders.length) { $('leaderboard').innerHTML = '<div class="empty">এখনো কেউ নেই</div>'; return; }
  var medals = ['🥇','🥈','🥉',''];
  $('leaderboard').innerHTML = leaders.slice(0,5).map(function(l,i){
    return '<div class="row-card"'+(l.me?' style="border-color:var(--blue)"':'')+'>'
      + '<span class="ic" style="background:'+l.color+'">'+esc(l.name[0])+'</span>'
      + '<div class="grow"><b>'+(medals[i]?medals[i]+' ':'')+esc(l.name)+'</b><p>এই সপ্তাহের আয়</p></div>'
      + '<b class="num">'+fmt(l.pts)+' Joy Coin</b></div>';
  }).join('');
}

/* ── growth: milestones, spin, promo ── */
var MILESTONES = [[5,200],[20,1000],[50,3000],[100,8000]];
var claimedMs = {}, spunToday = false, usedPromos = {};
var extraSpinsLeft = 3, secondDailyClaimed = false;
var streakSaveAvailable = false, questState = null;
function renderMilestones(){
  var count = parseInt($("ref-count").textContent) || 0;
  $("milestones").innerHTML = MILESTONES.map(function(m){
    var done = count >= m[0], got = claimedMs[m[0]];
    return '<div class="row-card" style="box-shadow:none;margin-bottom:9px"><div class="grow"><b>'
      + m[0] + ' বন্ধু</b><p>বোনাস 🪙 ' + fmt(m[1]) + ' Joy Coin · এখন ' + Math.min(count,m[0]) + '/' + m[0] + '</p></div>'
      + (got ? '<span class="pill gold">নেওয়া হয়েছে</span>'
        : done ? '<button class="btn btn-blue bonus-ready" style="min-height:38px;padding:6px 14px" onclick="claimMilestone(' + m[0] + ',' + m[1] + ')">📺 নাও</button>'
        : '<span class="note">বাকি ' + (m[0]-count) + ' জন</span>') + '</div>';
  }).join("");
}
function claimMilestone(need, bonus){
  if (LIVE) {
    // বিজ্ঞাপন দেখলে পুরো বোনাস, বিজ্ঞাপন না আসলে অর্ধেক
    adGate("milestone", "", function(nonce, nofill, done){
      apiCall("/api/milestones/claim", {nonce:nonce, nofill:nofill}).then(function(d){
        done();
        if (d.bonus) { claimedMs[need] = 1; haptic("success"); coinBurst();
          toast(d.ad_watched === false
            ? "বিজ্ঞাপন নেই এখন, তাই মাইলস্টোন বোনাস 🪙 " + fmt(d.bonus)
              + " পেলে — বিজ্ঞাপন থাকলে " + fmt(d.full_bonus || d.bonus) + " পেতে 📺"
            : "🎉 মাইলস্টোন বোনাস 🪙 " + fmt(d.bonus) + " Joy Coin!"); }
        else toast(d.error || "এখনো হয়নি");
        renderMilestones(); syncFromServer();
      }).catch(function(){ done(); toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
    });
    return;
  }
  claimedMs[need] = 1; addBalance(bonus); haptic("success");
  toast("মাইলস্টোন বোনাস 🪙 " + fmt(bonus)); renderMilestones();
}
function renderSpinBtn(){
  var b = $("spin-btn"); if (!b) return;
  if (!spunToday) {
    b.disabled = false; b.classList.add("bonus-ready");
    b.innerHTML = "📺 স্পিন করো";
  } else if (extraSpinsLeft > 0) {
    b.disabled = false; b.classList.add("bonus-ready");
    b.innerHTML = "📺 বিজ্ঞাপন দেখে আরেকটা spin 🎡 (বাকি " + extraSpinsLeft + "টা)";
  } else {
    b.disabled = true; b.classList.remove("bonus-ready");
    b.innerHTML = "✓ আজকের spin শেষ, কাল আবার এসো";
  }
}
function spin(){
  haptic("medium");
  if (tg && tg.initData) {
    if (!spunToday) {
      adGate("spin", "", function(nonce, nofill, done){
        apiCall("/api/spin", {nonce:nonce, nofill:nofill}).then(function(d){
          done();
          if (d.ok) { spunToday = true; renderSpinBtn(); coinBurst(); haptic("success");
            toast(d.ad_watched === false
              ? "বিজ্ঞাপন নেই এখন, তাই স্পিনে 🪙 " + d.prize + " পেলে — বিজ্ঞাপন থাকলে " + (d.full_max || SETTINGS.spinMax) + " পর্যন্ত পেতে 📺"
              : "🎉 স্পিনে জিতলে 🪙 " + d.prize + " Joy Coin! বিজ্ঞাপন দেখে আরও spin আছে 🎡");
            syncFromServer(); }
          else toast(d.error || "হয়নি");
        }).catch(function(){ done(); toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
      });
      return;
    }
    if (extraSpinsLeft <= 0) { toast("আজকের extra spin শেষ, কাল আবার এসো 🎡"); return; }
    adGate("spin_extra", "", function(nonce, nofill, done){
      apiCall("/api/spin/extra", {nonce:nonce, nofill:nofill}).then(function(d){
        done();
        if (d.ok) {
          if (d.extra_spins_left != null) extraSpinsLeft = d.extra_spins_left;
          else extraSpinsLeft = Math.max(0, extraSpinsLeft - 1);
          renderSpinBtn(); coinBurst(); haptic("success");
          toast(d.ad_watched === false
            ? "বিজ্ঞাপন নেই এখন, তাই extra spin-এ 🪙 " + d.prize + " পেলে — বিজ্ঞাপন থাকলে " + (d.full_max || SETTINGS.spinMax) + " পর্যন্ত পেতে 📺"
            : "🎉 Extra spin-এ জিতলে 🪙 " + d.prize + " Joy Coin! বাকি " + extraSpinsLeft + "টা 🎡");
          syncFromServer(); }
        else toast(d.error || "হয়নি");
      }).catch(function(){ done(); toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
    });
    return;
  }
  if (spunToday) { toast("আজকের স্পিন শেষ, কাল আবার এসো"); return; }
  spunToday = true; renderSpinBtn();
  var prizes = [10,15,20,25,30,SETTINGS.spinMax];
  var prize = prizes[Math.floor(Math.pow(Math.random(),1.6) * prizes.length)];
  setTimeout(function(){ addBalance(prize); haptic("success");
    toast("🎉 স্পিনে জিতলে 🪙 " + prize + " Joy Coin!"); }, 700);
}
function redeemPromo(){
  var code = $("promo-code").value.trim().toUpperCase();
  if (!code) { toast("আগে কোড লিখো"); return; }
  if (tg && tg.initData) {
    adGate("promo", code, function(nonce, nofill, done){
      apiCall("/api/promo/redeem", {code:code, nonce:nonce, nofill:nofill}).then(function(d){
        done();
        if (d.ok) { coinBurst(); haptic("success");
          toast(d.ad_watched === false
            ? "বিজ্ঞাপন নেই এখন, তাই 🪙 " + d.coins + " coin পেলে — বিজ্ঞাপন থাকলে " + (d.full_coins || d.coins) + " পেতে 📺"
            : "🎉 প্রোমো কোডে 🪙 " + d.coins + " Joy Coin! বন্ধুকে ডাকো, দুজনেই +" + SETTINGS.refBonus + " বোনাস 👥");
          syncFromServer(); }
        else toast(d.error || "কোডটা ঠিক নয়");
      }).catch(function(){ done(); toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
    });
    return;
  }
  var demoCodes = {JOY50:100};  // ৪০–১০০ কয়েন, প্রথম ১০০০ জন
  if (usedPromos[code]) { toast("এই কোড আগেই নিয়েছো"); return; }
  if (demoCodes[code]) { usedPromos[code]=1; addBalance(demoCodes[code]);
    haptic("success"); toast("প্রোমো কোডে 🪙 " + demoCodes[code] + " Joy Coin!"); }
  else toast("কোডটা ঠিক নয়");
}
function addBalance(n){
  S.balance += n; if (n > 0) S.earned += n;
  renderBalance();
}

/* ── levels, achievements, stats, language, support ── */
var LEVELS = [[0,"Bronze 🥉"],[1000,"Silver 🥈"],[5000,"Gold 🥇"],[20000,"Platinum 💎"],[50000,"VIP 👑"]];
function levelName(earned){ var n=LEVELS[0][1]; LEVELS.forEach(function(l){ if(earned>=l[0]) n=l[1]; }); return n; }
function renderAchievements(){
  var el = $("achievements"); if (!el) return;
  var items = [["প্রথম টাস্ক",1],["১০০ টাস্ক",0],["প্রথম প্রমোশন",1],["১০ বন্ধু",1],["১০,০০০ Joy Coin আয়",0]];
  el.innerHTML = items.map(function(a){
    return '<span class="pill ' + (a[1] ? "gold" : "") + '" style="margin:0 6px 8px 0;display:inline-block">'
      + (a[1] ? "🏅 " : "🔒 ") + a[0] + '</span>';
  }).join("");
}
function loadLiveStats(){
  var el = $("live-stats"); if (!el) return;
  el.style.display = "block";
  if (tg && tg.initData) {
    apiCall("/api/stats").then(function(d){
      if (d.ok) $("ls-text").textContent = "📊 মোট ইউজার " + fmt(d.users)
        + " · আজকের টাস্ক " + fmt(d.tasks_today) + " · চালু প্রমোশন " + fmt(d.active_campaigns);
    }).catch(function(){});
  } else {
    $("ls-text").textContent = "📊 ডেমো মোড — Telegram-এ বট থেকে খুললে আসল সংখ্যা দেখাবে";
  }
}
var LANG = "bn";
var I18N = {"হোম":"Home","টাস্ক":"Tasks","প্রমোশন":"Promote","বন্ধু":"Friends","প্রোফাইল":"Profile",
  "বন্ধুদের ডাকুন, আয় করুন":"Invite friends, earn Joy Coin"};
function toggleLang(){
  LANG = LANG === "bn" ? "en" : "bn";
  document.querySelectorAll("nav button span, h1").forEach(function(el){
    var t = el.textContent.trim();
    if (LANG === "en" && I18N[t]) { el.dataset.bn = t; el.textContent = I18N[t]; }
    else if (LANG === "bn" && el.dataset.bn) el.textContent = el.dataset.bn;
  });
  toast(LANG === "en" ? "Language: English" : "ভাষা: বাংলা");
}
function openSupport(){
  var url = "https://t.me/joygrom_bot";
  if (tg && tg.openTelegramLink) { try { tg.openTelegramLink(url); return; } catch(e){} }
  window.open(url, "_blank");
}

/* ── profile / settings / admin ── */
function toggleSw(el, name){
  el.classList.toggle('on');
  toast(name + (el.classList.contains('on') ? ' চালু হয়েছে' : ' বন্ধ হয়েছে'));
  haptic('success');
}
function toggleTheme(el){
  el.classList.toggle('on');
  document.documentElement.dataset.theme = el.classList.contains('on') ? 'dark' : 'light';
  try { localStorage.setItem('joygram_theme', el.classList.contains('on') ? 'dark' : 'light'); } catch(e){}
  toast(el.classList.contains('on') ? 'ডার্ক মোড চালু' : 'লাইট মোড চালু');
}
var IS_ADMIN = null;  // null=জানা নেই, true/false সার্ভার যাচাইয়ের পর
function apiCall(path, body){
  // timeout: ধীর/fail API যেন boot/gate অনন্ত আটকে না রাখে
  var ctrl = (typeof AbortController !== "undefined") ? new AbortController() : null;
  var timer = ctrl ? setTimeout(function(){ try{ ctrl.abort(); }catch(e){} }, 8000) : null;
  return fetch(path, {method: body ? "POST" : "GET",
    headers: {"Content-Type":"application/json",
              "X-Init-Data": (tg && tg.initData) || ""},
    signal: ctrl ? ctrl.signal : undefined,
    body: body ? JSON.stringify(body) : undefined})
    .then(function(r){ if (timer) clearTimeout(timer); return r.json(); })
    .catch(function(e){ if (timer) clearTimeout(timer); throw e; });
}
/* ── Force-join gate: channel-এ join না হলে app খুলবে না ── */
var GATE_CHANNEL = "joygramofficial";
function gateAdminNote(g){
  if (!g) return "";
  if (!g.enabled) return '<p class="note">📢 Channel gate বন্ধ আছে (সেটিংস থেকে চালু করা যাবে)।</p>';
  if (g.bot_admin) return '<p class="note">📢 Channel gate চালু ও কার্যকর — @'
    + esc(g.channel) + '-এ join না করলে app খুলবে না ✅</p>';
  return '<p class="note" style="color:var(--red);font-weight:700">⚠️ বট channel-এর admin নয়, '
    + 'তাই gate কাজ করছে না — user-রা এখন আটকাচ্ছে না। @joygrom_bot-কে @'
    + esc(g.channel) + ' channel-এর admin করে দাও, তারপর এখানে ✅ দেখাবে।</p>';
}
function gateJoin(){
  var url = "https://t.me/" + GATE_CHANNEL;
  if (tg && tg.openTelegramLink) tg.openTelegramLink(url);
  else window.open(url, "_blank");
}
function showGate(channel){
  GATE_CHANNEL = channel || GATE_CHANNEL;
  var g = document.getElementById("gate"); if (!g) return;
  $("gate-title").textContent = trText("আগে আমাদের channel-এ join করো");
  $("gate-text").textContent = trText("JoyGram-এর সব খবর, অফার আর বোনাসের খবর পেতে channel-এ join থাকতে হবে। Join না করলে app খুলবে না।");
  $("gate-chan").textContent = "@" + GATE_CHANNEL;
  $("gate-chan").style.display = "";
  $("gate-join").textContent = trText("📢 Channel-এ join করো");
  $("gate-join").style.display = "";
  $("gate-recheck").textContent = trText("✅ Join করেছি, আবার check করো");
  $("gate-recheck").style.display = "";
  var ico = g.querySelector(".gate-ico");
  if (ico) { ico.textContent = "📢"; ico.classList.remove("gate-spin"); }
  g.classList.add("on");
}
function showGateLoading(){
  var g = document.getElementById("gate"); if (!g) return;
  var ico = g.querySelector(".gate-ico");
  if (ico) { ico.textContent = ""; ico.classList.add("gate-spin"); }
  $("gate-title").textContent = trText("একটু অপেক্ষা করো…");
  $("gate-text").textContent = trText("Check করা হচ্ছে…");
  $("gate-chan").style.display = "none";
  $("gate-join").style.display = "none";
  $("gate-recheck").style.display = "none";
  var msg = document.getElementById("gate-msg"); if (msg) msg.textContent = "";
  g.classList.add("on");
}
function hideGate(){ var g = document.getElementById("gate"); if (g) g.classList.remove("on"); }
var _gateChecking = false, _gateLastCheck = 0, _gatePassed = false;
function checkGate(fresh, fromRecheck){
  if (!(tg && tg.initData)) return;          // browser/demo-তে gate নেই
  if (myTgId() === ADMIN_ID) { hideGate(); return; }  // মালিক কখনো আটকাবে না
  if (_gateChecking) return;
  _gateChecking = true;
  _gateLastCheck = Date.now();
  var msg = document.getElementById("gate-msg");
  // member হলে loading চোখে পড়ার আগেই শেষ: ২৫০ms-এর বেশি লাগলেই দেখাও
  var _loadTimer = null;
  if (!_gatePassed && !fromRecheck)
    _loadTimer = setTimeout(showGateLoading, 250);
  if (fromRecheck && msg) msg.textContent = trText("Check করা হচ্ছে…");
  // app খোলা = DB থেকে তাৎক্ষণিক সিদ্ধান্ত; recheck = API দিয়ে fresh যাচাই
  apiCall(fromRecheck ? "/api/gate?verify=1" : "/api/gate").then(function(d){
    if (_loadTimer) clearTimeout(_loadTimer);
    _gateChecking = false;
    if (!d.ok || !d.gate) {           // যাচাই হয়নি — ঢুকিয়ে না দিয়ে আটকাও
      showGate(GATE_CHANNEL);
      if (msg) msg.textContent = trText("Check করা যায়নি — আবার check করো।");
      return;
    }
    if (d.gate.blocked) {
      _gatePassed = false;
      showGate(d.gate.channel);
      if (msg) msg.textContent = d.gate.member === null
        ? trText("Check করা যায়নি — আবার check করো।")
        : (fromRecheck ? trText("এখনো join হয়নি — channel-এ join করে আবার check করো।") : "");
    } else {
      var wasBlocked = !_gatePassed;
      _gatePassed = true;
      hideGate();
      if (fromRecheck && wasBlocked) { haptic("success"); toast("✅ " + trText("স্বাগতম!")); syncFromServer(); }
    }
  }).catch(function(){
    if (_loadTimer) clearTimeout(_loadTimer);
    _gateChecking = false;
    showGate(GATE_CHANNEL);           // network fail — gate-এ আটকে recheck
    if (msg) msg.textContent = trText("Check করা যায়নি — আবার check করো।");
  });
}
var ADMIN_ID = 8326835410;   // শুধু এই Telegram ID-ই অ্যাডমিন
function myTgId(){ return (tg && tg.initDataUnsafe && tg.initDataUnsafe.user && tg.initDataUnsafe.user.id) || 0; }
function openAdminReal(){
  if (myTgId() !== ADMIN_ID) { toast("⛔ এই প্যানেল শুধু মালিকের জন্য"); return; }
  if (tg && tg.initData) {           // লাইভ: সার্ভার যাচাই করবে অ্যাডমিন কিনা
    openSheet('<h3>🛠 অ্যাডমিন প্যানেল</h3><p>লোড হচ্ছে…</p>');
    apiCall("/api/admin").then(function(d){
      if (!d.ok) { IS_ADMIN = false; toast("⛔ তুমি অ্যাডমিন নও"); closeSheet(); return; }
      IS_ADMIN = true; SERVER_SETTINGS = d.settings; var _me=(d.users||[]).filter(function(u){return u.id===myTgId();})[0]; if(_me){S.balance=_me.balance;S.earned=_me.earned;renderBalance();saveState();}
      applyServerSettings(d.settings);
      renderAdminLive(d);
    }).catch(function(){
      openSheet('<h3>🛠 অ্যাডমিন প্যানেল</h3><p>সার্ভারে পৌঁছানো যাচ্ছে না। '
        + 'ইন্টারনেট দেখে আবার চেষ্টা করো।</p>'
        + '<button class="btn btn-blue" onclick="openAdmin()">আবার চেষ্টা</button>'
        + '<button class="btn" style="width:100%;color:var(--muted)" onclick="closeSheet()">বন্ধ করুন</button>');
    });
    return;
  }
  renderAdminDemo();                  // ব্রাউজারে খুললে ডেমো
}

/* Admin code আলাদা file-এ: সাধারণ user-এর প্রথম load হালকা রাখতে
   শুধু মালিক admin panel খুললেই admin.js আসবে। */
var _adminJsLoading=false;
function openAdmin(){
  if (typeof renderAdminLive === "function") { openAdminReal(); return; }
  if (_adminJsLoading) return;
  _adminJsLoading=true;
  openSheet('<h3>🛠 অ্যাডমিন প্যানেল</h3><p>লোড হচ্ছে…</p>');
  var sc=document.createElement("script");
  sc.src="/admin.js?v=20261227d";
  sc.onload=function(){ _adminJsLoading=false; openAdminReal(); };
  sc.onerror=function(){ _adminJsLoading=false;
    openSheet('<h3>🛠 অ্যাডমিন প্যানেল</h3><p>লোড হয়নি — ইন্টারনেট দেখে আবার চেষ্টা করো।</p>'
      +'<button class="btn btn-blue" onclick="openAdmin()">আবার চেষ্টা</button>'); };
  document.head.appendChild(sc);
}

/* ── অ্যাডমিন সেটিংস: সার্ভারে থাকে, সব ইউজারের জন্য প্রযোজ্য ── */
var SETTINGS = {daily:25, dailyStreak:150, spinMin:10, spinMax:40,
  dailyNoAd:5, dailyStreakNoAd:30, spinMinNoAd:2, spinMaxNoAd:8, promoNoAdPct:50, refBonus:200,
  extraSpinLimit:3, secondDailyEnabled:1, secondDaily:25, secondDailyNoAd:5,
  streakSave:1, taskDouble:1, taskDoubleCap:100,
  questEnabled:1, questAds:5, questCoins:100, tabSwitchAd:1,
  refFirstTask:200, commissionPct:10, fee:1, holdDays:5, announce:"",
  adRewardBlock:"67643", adInterBlock:"int-67642", adCoins:20, adLimit:20,
  adCooldown:60, adIntervalMin:2, refShareAdCooldownMin:5, interCooldownMin:3,
  sellEnabled:1, sellRate:7500, sellMin:15000, reminders:1, forceJoin:1, forceJoinChannel:"joygramofficial",
  rewards:{sub:10,join:10,view:2,react:3,bot:30},
  margins:{sub:2,join:2,view:1,react:2,bot:6}};
var SERVER_SETTINGS = null;  // অ্যাডমিন ফর্মের জন্য পুরো সেটিংস
function applyServerSettings(st){
  if (!st) return;
  SETTINGS.daily = st.daily_bonus; SETTINGS.dailyStreak = st.daily_streak_bonus;
  SETTINGS.spinMin = st.spin_min; SETTINGS.spinMax = st.spin_max;
  if (st.daily_bonus_noad != null) SETTINGS.dailyNoAd = st.daily_bonus_noad;
  if (st.daily_streak_bonus_noad != null) SETTINGS.dailyStreakNoAd = st.daily_streak_bonus_noad;
  if (st.spin_min_noad != null) SETTINGS.spinMinNoAd = st.spin_min_noad;
  if (st.spin_max_noad != null) SETTINGS.spinMaxNoAd = st.spin_max_noad;
  if (st.promo_noad_pct != null) SETTINGS.promoNoAdPct = st.promo_noad_pct;
  if (st.extra_spin_daily_limit != null) SETTINGS.extraSpinLimit = st.extra_spin_daily_limit;
  if (st.second_daily_enabled != null) SETTINGS.secondDailyEnabled = st.second_daily_enabled;
  if (st.second_daily_bonus != null) SETTINGS.secondDaily = st.second_daily_bonus;
  if (st.second_daily_bonus_noad != null) SETTINGS.secondDailyNoAd = st.second_daily_bonus_noad;
  if (st.streak_save_enabled != null) SETTINGS.streakSave = st.streak_save_enabled;
  if (st.task_double_enabled != null) SETTINGS.taskDouble = st.task_double_enabled;
  if (st.task_double_cap != null) SETTINGS.taskDoubleCap = st.task_double_cap;
  if (st.daily_quest_enabled != null) SETTINGS.questEnabled = st.daily_quest_enabled;
  if (st.daily_quest_ads != null) SETTINGS.questAds = st.daily_quest_ads;
  if (st.daily_quest_coins != null) SETTINGS.questCoins = st.daily_quest_coins;
  if (st.tab_switch_ad_enabled != null) SETTINGS.tabSwitchAd = st.tab_switch_ad_enabled;
  SETTINGS.refBonus = st.ref_join_bonus; SETTINGS.refFirstTask = st.ref_first_task_bonus;
  SETTINGS.commissionPct = st.commission_pct; SETTINGS.holdDays = st.hold_days;
  SETTINGS.announce = st.announcement || "";
  if (st.adsgram_reward_block_id) SETTINGS.adRewardBlock = st.adsgram_reward_block_id;
  if (st.adsgram_interstitial_block_id) SETTINGS.adInterBlock = st.adsgram_interstitial_block_id;
  if (st.ad_reward_coins != null) SETTINGS.adCoins = st.ad_reward_coins;
  if (st.ad_daily_limit != null) SETTINGS.adLimit = st.ad_daily_limit;
  if (st.ad_cooldown_sec != null) SETTINGS.adCooldown = st.ad_cooldown_sec;
  if (st.interstitial_interval_min != null) SETTINGS.adIntervalMin = st.interstitial_interval_min;
  if (st.ref_share_ad_cooldown_min != null) SETTINGS.refShareAdCooldownMin = st.ref_share_ad_cooldown_min;
  if (st.interstitial_cooldown_min != null) SETTINGS.interCooldownMin = st.interstitial_cooldown_min;
  if (st.sell_enabled != null) SETTINGS.sellEnabled = st.sell_enabled;
  if (st.sell_coins_per_usd) SETTINGS.sellRate = st.sell_coins_per_usd;
  if (st.sell_min_coins) SETTINGS.sellMin = st.sell_min_coins;
  if (st.reminders_enabled != null) SETTINGS.reminders = st.reminders_enabled;
  if (st.force_join_enabled != null) SETTINGS.forceJoin = st.force_join_enabled;
  if (st.force_join_channel) SETTINGS.forceJoinChannel = st.force_join_channel;
  if (st.rewards) SETTINGS.rewards = st.rewards;
  if (st.margins) SETTINGS.margins = st.margins;
  if (st.milestones) MILESTONES = st.milestones.map(function(m){ return [m[0], m[1]]; });
  if (st.stars_packs) PACKS = st.stars_packs.map(function(pk){
    return {stars:pk[0], pts:pk[1], tag:""}; });
  applySettings();
}
function applySettings(){
  var map = {sub:'sub', group:'join', view:'view', react:'react', bot:'bot'};
  PROMO_TYPES.forEach(function(t){
    var k = map[t.id];
    if (SETTINGS.rewards[k] != null) t.reward = SETTINGS.rewards[k];
    if (SETTINGS.margins[k] != null) t.margin = SETTINGS.margins[k];
    t.price = t.reward + t.margin;
  });
  var b = document.getElementById("announce-banner");
  if (b) { b.style.display = SETTINGS.announce ? "" : "none";
           b.textContent = SETTINGS.announce ? "📢 " + SETTINGS.announce : ""; }
  var rc = $("ref-commission"); if (rc) rc.textContent = SETTINGS.commissionPct + "%";
  var rj = $("ref-join-bonus"); if (rj) rj.textContent = "+" + SETTINGS.refBonus + " Joy Coin";
  var rn = $("ref-join-note"); if (rn) rn.textContent = "বন্ধু যোগ দিলেই সে পাবে "
    + SETTINGS.refBonus + ", প্রথম টাস্কে তুমিও পাবে " + SETTINGS.refFirstTask;
  if (typeof renderRefHome === 'function') renderRefHome();
  var sn = $("spin-note");
  if (sn) sn.textContent = "📺 বিজ্ঞাপন দেখে স্পিন করলে " + SETTINGS.spinMin + "–"
    + SETTINGS.spinMax + " Joy Coin, বিজ্ঞাপন না আসলে " + SETTINGS.spinMinNoAd + "–" + SETTINGS.spinMaxNoAd
    + " coin! Free spin-এর পর বিজ্ঞাপন দেখে আরও " + SETTINGS.extraSpinLimit + "টা extra spin 🎡";
  var sp = $("spin-prizes");
  if (sp) sp.textContent = SETTINGS.spinMin + "–" + SETTINGS.spinMax;
  var ds = $("daily-sub");
  if (ds) ds.textContent = "📺 বিজ্ঞাপন দেখে +" + SETTINGS.daily + " coin নাও (বিজ্ঞাপন না আসলে +"
    + SETTINGS.dailyNoAd + ") — টানা ৭ দিন এলে বিজ্ঞাপনসহ +" + SETTINGS.dailyStreak + " coin বড় বোনাস!";
  var pn = $("promo-note");
  if (pn) pn.textContent = "বিজ্ঞাপন না আসলে কোডের " + SETTINGS.promoNoAdPct + "% coin পাবে — বিজ্ঞাপন দেখলেই পুরোটা!";
  renderPromoTypes(); calcPromo(); renderPacks(); renderStreak(); renderMilestones(); renderSpinBtn();
  if (typeof renderQuest === 'function') renderQuest();
  renderAdCard(); initAdsgram(); renderSell();
}
function saveSettings(){
  if (!SERVER_SETTINGS) { toast("আগে অ্যাডমিন প্যানেল রিফ্রেশ করো"); return; }
  var st = JSON.parse(JSON.stringify(SERVER_SETTINGS));
  var fields = {daily_bonus:"set-daily", daily_streak_bonus:"set-dailyStreak",
    spin_min:"set-spinMin", spin_max:"set-spinMax",
    daily_bonus_noad:"set-dailyNoAd", daily_streak_bonus_noad:"set-dailyStreakNoAd",
    spin_min_noad:"set-spinMinNoAd", spin_max_noad:"set-spinMaxNoAd",
    promo_noad_pct:"set-promoNoAdPct", ref_join_bonus:"set-refBonus",
    extra_spin_daily_limit:"set-extraSpinLimit",
    second_daily_enabled:"set-secondDailyEnabled",
    second_daily_bonus:"set-secondDaily",
    second_daily_bonus_noad:"set-secondDailyNoAd",
    streak_save_enabled:"set-streakSave",
    task_double_enabled:"set-taskDouble",
    task_double_cap:"set-taskDoubleCap",
    daily_quest_enabled:"set-questEnabled",
    daily_quest_ads:"set-questAds",
    daily_quest_coins:"set-questCoins",
    tab_switch_ad_enabled:"set-tabSwitchAd",
    ref_first_task_bonus:"set-refFirstTask", commission_pct:"set-commissionPct",
    commission_days:"set-commissionDays", daily_fee:"set-fee", hold_days:"set-holdDays",
    qty_min:"set-qtyMin", qty_max:"set-qtyMax", promo_min_coins:"set-promoMin",
    promo_max_coins:"set-promoMax", promo_max_uses:"set-promoUses",
    ad_reward_coins:"set-adCoins", ad_daily_limit:"set-adLimit",
    ad_cooldown_sec:"set-adCooldown",
    interstitial_cooldown_min:"set-interCooldown",
    sell_enabled:"set-sellEnabled", sell_coins_per_usd:"set-sellRate",
    sell_min_coins:"set-sellMin", reminders_enabled:"set-reminders",
    ad_watch_enabled:"set-adWatchEnabled",
    force_join_enabled:"set-forceJoin",
    daily_code_enabled:"set-dailyCodeEnabled",
    daily_code_coins:"set-dailyCodeCoins",
    daily_code_hour:"set-dailyCodeHour",
    daily_code_hour_end:"set-dailyCodeHourEnd",
    daily_msg_enabled:"set-dailyMsgEnabled",
    daily_msg_per_day:"set-dailyMsgPerDay",
    daily_msg_hour:"set-dailyMsgHour",
    daily_msg_hour_end:"set-dailyMsgHourEnd",
    new_task_msg_enabled:"set-newTaskMsg",
    };
  Object.keys(fields).forEach(function(k){
    var el = document.getElementById(fields[k]);
    if (el) st[k] = Math.max(0, parseInt(el.value) || 0);
  });
  ["sub","join","view","react","bot"].forEach(function(t){
    var r = document.getElementById("set-reward-" + t);
    var m = document.getElementById("set-margin-" + t);
    if (r) st.rewards[t] = Math.max(0, parseInt(r.value) || 0);
    if (m) st.margins[t] = Math.max(0, parseInt(m.value) || 0);
  });
  function parsePairs(id){
    var el = document.getElementById(id); if (!el) return null;
    var out = [];
    el.value.split("\n").forEach(function(line){
      var parts = line.split(/[=,:\s]+/).filter(Boolean);
      if (parts.length >= 2) out.push([parseInt(parts[0])||0, parseInt(parts[1])||0]);
    });
    return out.length ? out : null;
  }
  var ms = parsePairs("set-milestones"); if (ms) st.milestones = ms;
  var pk = parsePairs("set-packs"); if (pk) st.stars_packs = pk;
  var awp = document.getElementById("set-adWatchPrizes");
  if (awp) st.ad_watch_prizes = awp.value.split(/[,\s]+/).filter(Boolean)
    .map(function(x){ return parseInt(x) || 0; });
  var awm = document.getElementById("set-adWatchMinAds");
  if (awm) st.ad_watch_min_ads = awm.value.split(/[,\s]+/).filter(Boolean)
    .map(function(x){ return parseInt(x) || 0; });
  var wp = document.getElementById("set-weekly");
  if (wp) st.weekly_prizes = wp.value.split(/[,\s]+/).filter(Boolean)
    .map(function(x){ return parseInt(x) || 0; });
  var a = document.getElementById("set-announce");
  if (a) st.announcement = a.value.trim();
  var arb = document.getElementById("set-adRewardBlock");
  if (arb) st.adsgram_reward_block_id = arb.value.trim();
  var aib = document.getElementById("set-adInterBlock");
  if (aib) st.adsgram_interstitial_block_id = aib.value.trim();
  var fjc = document.getElementById("set-forceJoinChannel");
  if (fjc) st.force_join_channel = fjc.value.trim();
  apiCall("/api/admin/settings", st).then(function(d){
    if (!d.ok) { toast(d.error || "সেভ হয়নি"); return; }
    SERVER_SETTINGS = d.settings; applyServerSettings(d.settings);
    haptic("success"); toast("সেটিংস সার্ভারে সেভ হয়েছে ✅ সবার জন্য প্রযোজ্য");
  }).catch(function(){ toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
}
/* ── Adsgram বিজ্ঞাপন (rewarded + interstitial) ──
   block ID অ্যাডমিন সেটিংসে না বসালে পুরোপুরি বন্ধ/অদৃশ্য।
   rewarded: ইউজার নিজে চাপ দিয়ে দেখে কয়েন পায়।
   interstitial: অটো, শুধু স্ক্রিন বদলালে, নির্দিষ্ট মিনিটে সর্বোচ্চ একবার,
   টাস্ক যাচাইয়ের শিট খোলা থাকলে কখনো নয়। */
var AD_REMAINING = null;      // আজ আর কয়টা rewarded বাকি (সার্ভার থেকে)
var _adRewardCtl = null, _adInterCtl = null;
var _adRewardBlock = "", _adInterBlock = "", _adSdkLoading = false, _adBusy = false;
var _adLastMem = 0;  // sessionStorage না চললেও interval মানা হবে
function adsEnabled(){ return !!(LIVE && (SETTINGS.adRewardBlock || SETTINGS.adInterBlock)); }
function renderAdCard(){
  var show = !!(LIVE && SETTINGS.adRewardBlock && SETTINGS.adCoins > 0 && SETTINGS.adLimit > 0);
  var title = trText("📺 বিজ্ঞাপন দেখে") + " " + SETTINGS.adCoins + " " + trText("কয়েন নাও");
  var remainTxt = (AD_REMAINING != null)
    ? " · " + trText("আজ আর") + " " + AD_REMAINING + " " + trText("বার দেখতে পারবে") : "";
  var card = document.getElementById("ad-card");
  if (card) {
    card.style.display = show ? "" : "none";
    if (show) {
      var t = $("ad-title"), sub = $("ad-sub"), btn = $("ad-btn");
      if (t) t.textContent = title;
      if (sub) sub.textContent = (AD_REMAINING != null)
        ? trText("আজ আর") + " " + AD_REMAINING + " " + trText("বার দেখতে পারবে")
        : trText("ছোট্ট একটা বিজ্ঞাপন দেখলেই Joy Coin তোমার ব্যালান্সে");
      if (btn) {
        btn.disabled = _adBusy || AD_REMAINING === 0;
        btn.textContent = AD_REMAINING === 0 ? trText("আজ শেষ") : trText("দেখো");
      }
    }
  }
  // বাকি সব পেজের ছোট কার্ড — একই হিসাব, একই limit
  document.querySelectorAll(".ad-mini").forEach(function(mini){
    mini.style.display = show ? "" : "none";
    if (!show) return;
    var mt = mini.querySelector(".ad-mini-title");
    var ms = mini.querySelector(".ad-mini-sub");
    var mb = mini.querySelector(".ad-mini-btn");
    if (mt) mt.textContent = title;
    if (ms) ms.textContent = trText(ms.getAttribute("data-sub") || "") + remainTxt;
    if (mb) {
      mb.disabled = _adBusy || AD_REMAINING === 0;
      mb.textContent = AD_REMAINING === 0 ? trText("আজ শেষ") : trText("দেখো");
    }
  });
}
function initAdsgram(){
  if (!adsEnabled()) return;
  if (window.Adsgram) { _adsgramReady(); return; }
  if (_adSdkLoading) return;
  _adSdkLoading = true;
  var sc = document.createElement("script");
  sc.src = "https://sad.adsgram.ai/js/sad.min.js";
  sc.onload = function(){ _adSdkLoading = false; _adsgramReady(); };
  sc.onerror = function(){ _adSdkLoading = false; };  // SDK না এলে চুপচাপ বন্ধ
  document.head.appendChild(sc);
}
function _adsgramReady(){
  if (!window.Adsgram) return;
  try {
    if (SETTINGS.adRewardBlock && SETTINGS.adRewardBlock !== _adRewardBlock) {
      _adRewardCtl = window.Adsgram.init({blockId: SETTINGS.adRewardBlock});
      _adRewardBlock = SETTINGS.adRewardBlock;
    }
    if (SETTINGS.adInterBlock && SETTINGS.adInterBlock !== _adInterBlock) {
      _adInterCtl = window.Adsgram.init({blockId: SETTINGS.adInterBlock});
      _adInterBlock = SETTINGS.adInterBlock;
      // সেশনের শুরু থেকে হিসাব: প্রথম অটো বিজ্ঞাপনও interval পরেই আসবে
      try {
        if (!sessionStorage.getItem("joygram_ad_last"))
          sessionStorage.setItem("joygram_ad_last", String(Date.now()));
      } catch(e){}
      if (!_adLastMem) _adLastMem = Date.now();
    }
  } catch(e){}
}
/* ── Bonus ad-gate: daily/spin/promo-তে আগে বিজ্ঞাপন, তারপর bonus ──
   Server থেকে একবারের nonce নিয়ে বিজ্ঞাপন দেখায়; বিজ্ঞাপন শেষ হলেই
   nonce সহ claim। বিজ্ঞাপন না থাকলে (no-fill) ছোট্ট অপেক্ষার পর তবুও
   bonus — user আটকে যাবে না। মাঝপথে বন্ধ করলে bonus নয়, আবার চেষ্টা। */
var _gateBusy = false;
function coinBurst(){
  try {
    var box = document.createElement("div"); box.className = "coin-burst";
    for (var i=0;i<10;i++){
      var c = document.createElement("i"); c.textContent = "J";
      var ang = (i/10)*Math.PI*2, dist = 70 + Math.random()*60;
      c.style.setProperty("--dx", Math.round(Math.cos(ang)*dist) + "px");
      c.style.setProperty("--dy", Math.round(Math.sin(ang)*dist - 40) + "px");
      box.appendChild(c);
    }
    document.body.appendChild(box);
    setTimeout(function(){ box.remove(); }, 1200);
  } catch(e){}
}
function adGate(kind, code, claim){
  if (_gateBusy) return;
  _gateBusy = true;
  var done = function(){ _gateBusy = false; };
  apiCall("/api/ad/start", {kind:kind, code:code || ""}).then(function(d){
    if (!d.ok) { done(); toast(d.error || "হয়নি"); return; }
    var nonce = d.nonce;
    var doClaim = function(nofill){ claim(nonce, !!nofill, done); };
    if (!d.ad) { doClaim(true); return; }  // বিজ্ঞাপন চালু নেই — সরাসরি bonus
    var noFill = function(){
      toast("বিজ্ঞাপন নেই এখন — একটু অপেক্ষা করো, কম bonus পাবে; বিজ্ঞাপন থাকলে বেশি পেতে 📺");
      setTimeout(function(){ doClaim(true); }, 8500);
    };
    var showAd = function(){
      _adBusy = true; renderAdCard();
      _adRewardCtl.show().then(function(r){
        _adBusy = false; renderAdCard();
        if (r && r.done) doClaim(false);
        else { done(); toast("বিজ্ঞাপন শেষ করলেই bonus পাবে — আবার চেষ্টা করো 📺"); }
      }).catch(function(){ _adBusy = false; renderAdCard(); noFill(); });
    };
    if (_adRewardCtl) showAd();
    else {
      initAdsgram(); toast("বিজ্ঞাপন তৈরি হচ্ছে… 📺");
      setTimeout(function(){ if (_adRewardCtl) showAd(); else noFill(); }, 2500);
    }
  }).catch(function(){ done(); toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
}
function watchRewardAd(){
  if (_adBusy || !LIVE || !SETTINGS.adRewardBlock) return;
  if (AD_REMAINING === 0) { toast(trText("আজকের বিজ্ঞাপনের সীমা শেষ, কাল আবার এসো")); return; }
  if (!_adRewardCtl) { initAdsgram(); toast(trText("বিজ্ঞাপন তৈরি হচ্ছে, একটু পরে আবার চেষ্টা করো")); return; }
  _adBusy = true; renderAdCard();
  _adRewardCtl.show().then(function(result){
    _adBusy = false;
    if (result && result.done) {
      apiCall("/api/ad/reward", {}).then(function(d){
        if (d.ok) {
          if (d.remaining != null) AD_REMAINING = d.remaining;
          haptic("success");
          toast("📺 +" + d.reward + " Joy Coin " + trText("যোগ হয়েছে"));
          syncFromServer();
        } else {
          if (d.remaining != null) AD_REMAINING = d.remaining;
          toast(d.error || trText("হয়নি"));
        }
        renderAdCard();
      }).catch(function(){ toast(trText("সার্ভারে পৌঁছানো যাচ্ছে না")); renderAdCard(); });
    } else {
      toast(trText("বিজ্ঞাপন শেষ করলেই কয়েন পাবে"));
      renderAdCard();
    }
  }).catch(function(){
    _adBusy = false;
    toast(trText("এখন বিজ্ঞাপন নেই, পরে আবার চেষ্টা করো"));
    renderAdCard();
  });
}
/* ── Interstitial: সব জায়গা মিলিয়ে একটা shared cooldown ──
   entry (১ মিনিট পর), referral share, task শেষ, campaign বানানো —
   সব একই cooldown (admin setting, default ৩ মিনিট, 0 = বন্ধ) মানে,
   যাতে পরপর বিজ্ঞাপন না আসে। Sheet খোলা থাকলে কখনো নয়।
   No-fill হলে user আটকায় না, কাজ এগিয়ে যায়। */
var _interLastAt = 0;
function interCooldownMs(){
  var m = SETTINGS.interCooldownMin == null ? 3 : SETTINGS.interCooldownMin;
  return m * 60000;
}
function interLastAt(){
  var last = _interLastAt;
  try { last = Math.max(last, parseInt(localStorage.getItem("joygram_inter_at") || "0", 10) || 0); } catch(e){}
  return last;
}
function markInterShown(){
  _interLastAt = Date.now();
  try { localStorage.setItem("joygram_inter_at", String(_interLastAt)); } catch(e){}
}
function sheetOpen(){
  var overlay = document.getElementById("overlay");
  return !!(overlay && overlay.classList.contains("on"));
}
/* Interstitial দেখানোর চেষ্টা; done() সবসময় ডাকা হবে (বিজ্ঞাপন
   দেখানো হোক, cooldown-এ আটকাক, বা no-fill হোক) — কাজ আটকাবে না। */
function showInterstitial(done){
  done = done || function(){};
  var cool = interCooldownMs();
  if (!LIVE || !cool || _adBusy || !_adInterCtl || sheetOpen()
      || Date.now() - interLastAt() < cool) {
    if (LIVE && !_adInterCtl) initAdsgram();
    done(); return;
  }
  markInterShown();
  _adBusy = true; renderAdCard();
  var finished = false;
  function fin(){ if (!finished) { finished = true; _adBusy = false; renderAdCard(); done(); } }
  try {
    _adInterCtl.show().then(fin).catch(fin);
    setTimeout(fin, 45000);  // বিজ্ঞাপন আটকে গেলেও কাজ এগোবে
  } catch(e){ fin(); }
}
var _interShownThisSession = false;
function maybeShowInterstitial(){
  // অ্যাপে ঢোকার ১ মিনিট পর একবার, shared cooldown মেনে
  if (!LIVE || _interShownThisSession || _adBusy) return;
  if (!_adInterCtl) { initAdsgram(); setTimeout(maybeShowInterstitial, 5000); return; }
  if (sheetOpen()) { setTimeout(maybeShowInterstitial, 10000); return; }
  var waitMs = interCooldownMs() - (Date.now() - interLastAt());
  if (interCooldownMs() && waitMs > 0) {
    setTimeout(maybeShowInterstitial, Math.min(waitMs + 1000, 10 * 60000));
    return;
  }
  _interShownThisSession = true;
  showInterstitial();
}
setTimeout(maybeShowInterstitial, 60000);


/* ── live server sync (Telegram-এর ভেতরে সার্ভার থেকে খুললে) ── */
var LIVE = !!(tg && tg.initData);
function syncFromServer(){
  if (!LIVE || window._syncing) return;
  window._syncing = 1;
  apiCall("/api/me").then(function(d){
    if (!d.ok) { if (!window._syncErrShown) { window._syncErrShown = 1; toast("ব্যালান্স আসছে না: " + (d.error || "অজানা")); } return; }
    S.balance = d.user.balance;
    S.earned = d.user.earned;
    S.spent = d.user.spent;
    renderBalance();
    S.refEarned = d.ref_earned || 0;
    S.refCount = d.referrals || 0;
    S.tasksDone = d.tasks_done || 0;
    S.streakDay = d.user.streak || 0;
    S.dailyClaimed = d.user.last_daily === new Date().toLocaleDateString("en-CA", {timeZone:"Asia/Dhaka"});
    if (d.bonus_state) {
      spunToday = !!d.bonus_state.spin_claimed;
      if (d.bonus_state.extra_spins_left != null) extraSpinsLeft = d.bonus_state.extra_spins_left;
      secondDailyClaimed = !!d.bonus_state.second_daily_claimed;
      streakSaveAvailable = !!d.bonus_state.streak_save_available;
      questState = d.bonus_state.quest || null;
      renderSpinBtn(); renderQuest();
    }
    if (d.claimed_milestones) d.claimed_milestones.forEach(function(m){ claimedMs[m] = 1; });
    if (d.ad && d.ad.remaining != null) AD_REMAINING = d.ad.remaining;
    if (d.wallet) { SELL.wallet = d.wallet;
      if (d.wallet.provider) SELL.provider = d.wallet.provider; }
    if (d.sales) SELL.sales = d.sales;
    renderSell();
    if (d.settings) applyServerSettings(d.settings);
    renderAdCard();
    var todayStart = new Date(); todayStart.setHours(0,0,0,0);
    refs = (d.friends || []).map(function(f){
      return {name:f.name || "বন্ধু", user:f.username ? "@"+f.username : "ID "+f.id,
              when:new Date(f.created*1000).toLocaleDateString("bn-BD"),
              earned:f.earned || 0, color:"#22b573", created:f.created};
    });
    S.refToday = refs.filter(function(r){ return r.created*1000 >= todayStart.getTime(); }).length;
    renderRefs(); renderStreak();
    if (d.level) { var ml = $("my-level"); if (ml) ml.textContent = d.level.level; }
    if (d.achievements) {
      var el = $("achievements");
      if (el) el.innerHTML = d.achievements.map(function(a){
        return '<span class="pill ' + (a.done ? "gold" : "") + '" style="margin:0 6px 8px 0;display:inline-block">'
          + (a.done ? "🏅 " : "🔒 ") + a.name + '</span>';
      }).join("");
    }
    txs = d.history.map(function(h){
      return {icon:"i-task", color: h.amount >= 0 ? "#22b573" : "#e5484d",
              title: h.text, amt: h.amount, when: new Date(h.at*1000).toLocaleString("bn-BD")};
    });
    renderBalance(); renderTx(); renderMilestones(); saveState();
  }).catch(function(e){}).then(function(){ window._syncing = 0; });
  apiCall("/api/tasks").then(function(d){
    if (!d.ok) return;
    var icons = {sub:["i-send","#229ed9","channel"], join:["i-send","#0ea5a4","channel"],
                 bot:["i-bot","#7c5cff","bot"], view:["i-eye","#22b573","post"],
                 react:["i-heart","#e5484d","post"], boost:["i-boost","#f5a623","special"],
                 quiz:["i-star","#f5a623","special"]};
    TASKS = d.tasks.map(function(t){
      var m = icons[t.type] || icons.view;
      return {id:t.id, cat:m[2], icon:m[0], color:m[1], title:t.title,
              desc:"সম্পন্ন করে Joy Coin নিন", reward:t.reward, left:999,
              link:t.link, done:!!t.done, quiz:t.type==="quiz"};
    });
    renderTasks();
  }).catch(function(){});
  apiCall("/api/campaigns").then(function(d){
    if (!d.ok) return;
    promos = d.campaigns.map(function(c){
      return {id:c.id, type:c.type === "join" ? "group" : c.type,
              target:c.link.replace("https://",""),
              qty:c.qty, done:c.done, price:Math.round(c.price/Math.max(1,c.qty)),
              status:c.status};
    });
    renderPromos(); renderBalance();
  }).catch(function(){});
  apiCall("/api/leaderboard").then(function(d){
    if (!d.ok) return;
    var colors = ["#f5a623","#229ed9","#e5484d","#7c5cff","#22b573"];
    leaders = d.leaders.slice(0,5).map(function(l,i){
      return {name:l.name || "ইউজার", pts:l.earned, color:colors[i % colors.length]};
    });
    renderLeaders();
    renderAdWatch(d.ad_watch);
  }).catch(function(){});
  loadLiveStats();
}

/* ── multi-language: পুরো অ্যাপ নির্বাচিত ভাষায় ── */
var LANGS = [
  ["bn","বাংলা","🇧🇩"],["en","English","🇬🇧"],["hi","हिन्दी","🇮🇳"],["ur","اردو","🇵🇰"],
  ["ar","العربية","🇸🇦"],["ru","Русский","🇷🇺"],["es","Español","🇪🇸"],["id","Indonesia","🇮🇩"],
  ["tr","Türkçe","🇹🇷"],["fa","فارسی","🇮🇷"],["pt","Português","🇧🇷"],["fr","Français","🇫🇷"]
];
var DICT = null;
function ensureDict(cb){
  if (DICT) { cb(true); return; }
  if (window.JG_DICT) { DICT = window.JG_DICT; cb(true); return; }
  var sc = document.createElement("script");
  sc.src = "/lang.js?v=20261227d";
  sc.onload = function(){ DICT = window.JG_DICT || {}; cb(true); };
  sc.onerror = function(){ cb(false); };
  document.head.appendChild(sc);
}

var CUR_LANG = "bn";
function trText(t){
  if (CUR_LANG === "bn" || !t || !DICT) return t;
  var d = DICT[CUR_LANG] || {};
  var out = t, keys = Object.keys(d).sort(function(a,b){return b.length-a.length;});
  keys.forEach(function(k){ if (out.indexOf(k) > -1) out = out.split(k).join(d[k]); });
  out = out.replace(/[০-৯]/g, function(c){ return "0123456789"["০১২৩৪৫৬৭৮৯".indexOf(c)]; });
  return out;
}
function translatePage(){
  if (CUR_LANG !== "bn" && !DICT) { ensureDict(function(){ translatePage(); }); return; }
  document.documentElement.lang = CUR_LANG;
  document.documentElement.dir = ["ar","ur","fa"].indexOf(CUR_LANG) > -1 ? "rtl" : "ltr";
  var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  var nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  nodes.forEach(function(n){
    if (!n._bn) n._bn = n.nodeValue;
    n.nodeValue = trText(n._bn);
  });
  document.querySelectorAll("[placeholder]").forEach(function(el){
    if (!el._bnPh) el._bnPh = el.placeholder;
    el.placeholder = trText(el._bnPh);
  });
}
function setLang(code, silent){
  function apply(){
    CUR_LANG = code;
    try { localStorage.setItem("joygram_lang", code); } catch(e){}
    translatePage(); closeSheet(); renderAdCard();
    if (!silent) {
      var name = (LANGS.find(function(l){return l[0]===code;}) || [])[1] || code;
      toast("🌐 " + name);
    }
  }
  if (code === "bn" || DICT) apply();
  else ensureDict(function(ok){ if (ok) apply(); else toast("🌐 …"); });
}
function openLangPicker(){
  openSheet("<h3>🌐 ভাষা বেছে নাও</h3><p>পুরো অ্যাপ এই ভাষায় দেখাবে।</p>"
    + LANGS.map(function(l){
        return '<button class="btn ' + (CUR_LANG===l[0] ? "btn-blue" : "btn-soft")
          + '" style="margin:0 0 8px;text-align:left" onclick="setLang(\'' + l[0] + '\')">'
          + l[2] + " " + l[1] + (CUR_LANG===l[0] ? " ✓" : "") + "</button>";
      }).join("")
    + '<button class="btn" style="width:100%;color:var(--muted)" onclick="closeSheet()">বন্ধ করুন</button>');
}

/* ── init ── */
(function init(){
  var _ab = document.getElementById('admin-btn');
  if (_ab && myTgId() === ADMIN_ID) _ab.style.display = '';
  if (location.search.indexOf('admin=1') > -1) setTimeout(openAdmin, 400);
  var gc=$('growth-card'); if(gc){ gc.style.display='block'; $('v-home').appendChild(gc); }
  renderMilestones();
  var _theme = null;
  try { _theme = localStorage.getItem('joygram_theme'); } catch(e){}
  var dark = _theme !== 'light';  /* premium dark+gold default; user toggle respected */
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  if (dark) $('sw-theme').classList.add('on');
  if (tg && tg.initDataUnsafe && tg.initDataUnsafe.user) {
    var u = tg.initDataUnsafe.user;
    var name = u.first_name || 'জয়';
    $('prof-name').textContent = name;
    $('prof-user').innerHTML = (u.username ? '@'+esc(u.username) : '') + ' · ID <span class="num">'+u.id+'</span>';
    $('head-avatar').textContent = name[0];
    $('prof-avatar').textContent = name[0];
    $('ref-link').value = 'https://t.me/joygrom_bot?start=ref_' + u.id;
  }
  renderStreak(); renderTasks(); renderPromoTypes(); calcPromo();
  renderPromos(); renderVerified(); renderPacks(); renderTx();
  applySettings();
  renderRefs(); renderLeaders(); renderBalance(); loadLiveStats();
  if (LIVE) { checkGate(true); syncFromServer(); setInterval(function(){ if(window._bsync) return; window._bsync=1; apiCall('/api/balance').then(function(d){ if(d.ok){S.balance=d.balance;S.earned=d.earned;renderBalance();} }).catch(function(){}).then(function(){window._bsync=0;}); }, 100); setInterval(syncFromServer, 5000); document.addEventListener('visibilitychange', function(){ if (!document.hidden) { syncFromServer(); if (Date.now() - _gateLastCheck > 10000) checkGate(true); } }); }
  /* রেফারেল লিংক দিয়ে এলে নতুন ইউজার বোনাস পাবে */
  var _sp = (tg && tg.initDataUnsafe && tg.initDataUnsafe.start_param) || "";
  if (!LIVE && _sp.indexOf("ref_") === 0 && _sp !== "ref_" + myTgId() && !S.refBonusClaimed) {
    S.refBonusClaimed = true; S.balance += SETTINGS.refBonus; S.earned += SETTINGS.refBonus; saveState(); renderBalance();
    setTimeout(function(){ toast("🎁 রেফারেল বোনাস +" + SETTINGS.refBonus + " Joy Coin!"); }, 600);
  }
  try { var _sl = localStorage.getItem("joygram_lang"); if (_sl && _sl !== "bn") setLang(_sl, true); } catch(e){}
  window.__jgBooted = true;
  var _ld = document.getElementById("boot-loader");
  if (_ld) {
    var _t0 = Date.now();
    (function _hide(){
      if (window.__jgCss || Date.now() - _t0 > 1200) { _ld.style.transition = "opacity .25s"; _ld.style.opacity = "0"; setTimeout(function(){ _ld.style.display = "none"; }, 260); }
      else setTimeout(_hide, 60);
    })();
  }
})();
