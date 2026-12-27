var ADM = null;  // সর্বশেষ অ্যাডমিন ডেটা
function admBtn(label, onclick, soft){
  return '<button class="btn ' + (soft ? 'btn-soft' : '')
    + '" style="min-height:36px;padding:5px 10px;font-size:13px" onclick="'
    + onclick + '">' + label + '</button>';
}
function renderAdminLive(d){
  ADM = d;
  var st = d.stats;
  var statusNames = {pending:"⏳ অপেক্ষমাণ", active:"▶️ চলমান", paused:"⏸ থামানো",
                     done:"✅ সম্পন্ন", cancelled:"❌ বাতিল", rejected:"❌ প্রত্যাখ্যাত"};
  var typeNames = {sub:"সাবস্ক্রাইবার", join:"গ্রুপ মেম্বার", view:"পোস্ট ভিউ",
                   react:"রিঅ্যাকশন", bot:"বট স্টার্ট", quiz:"কুইজ"};
  function campRow(c){
    var btns = "";
    if (c.status === "pending")
      btns += admBtn("অনুমোদন", "adminDecide(" + c.id + ",1)", 1)
            + admBtn("বাতিল", "adminDecide(" + c.id + ",0)");
    if (c.status === "active")
      btns += admBtn("থামাও", "adminCampaign(" + c.id + ",'pause')", 1);
    if (c.status === "paused")
      btns += admBtn("চালু করো", "adminCampaign(" + c.id + ",'resume')", 1);
    if (["pending","active","paused"].indexOf(c.status) > -1)
      btns += admBtn("বাতিল+ফেরত", "adminCampaign(" + c.id + ",'cancel')");
    btns += admBtn("✏️ এডিট", "adminEditCampaign(" + c.id + ")", 1)
          + admBtn("🗑 মুছো", "adminCampaign(" + c.id + ",'delete')");
    return '<div class="row-card" style="box-shadow:none;margin-bottom:9px;align-items:flex-start">'
      + '<div class="grow"><b>' + esc(c.link) + '</b>'
      + '<p>' + (typeNames[c.type] || c.type) + ' · ' + (statusNames[c.status] || c.status)
      + '<br>অগ্রগতি ' + c.done + '/' + c.qty + ' · প্রতি জনে পাবে 🪙 ' + (c.unit_reward || "-")
      + ' · মোট দাম 🪙 ' + fmt(c.price)
      + '<br>মালিক: ' + esc(c.owner_name || "") + ' (ID ' + c.owner + ')</p>'
      + '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">' + btns + '</div></div></div>';
  }
  function taskRowAdm(t){
    return '<div class="row-card" style="box-shadow:none;margin-bottom:9px;align-items:flex-start">'
      + '<div class="grow"><b>' + esc(t.title) + '</b>'
      + '<p>' + (typeNames[t.type] || t.type) + ' · 🪙 ' + t.reward
      + ' · ' + (t.active ? "▶️ চালু" : "⏸ বন্ধ")
      + ' · সম্পন্ন করেছে ' + t.completions + ' জন'
      + (t.campaign_id ? ' · ক্যাম্পেইন #' + t.campaign_id : ' · নিজের টাস্ক')
      + (t.link ? '<br>' + esc(t.link) : '') + '</p>'
      + '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">'
      + admBtn(t.active ? "বন্ধ করো" : "চালু করো", "adminTask(" + t.id + ",'toggle')", 1)
      + admBtn("✏️ এডিট", "adminEditTask(" + t.id + ")", 1)
      + admBtn("🗑 মুছো", "adminTask(" + t.id + ",'delete')")
      + '</div></div></div>';
  }
  function userRow(u){
    return '<div class="row-card" style="box-shadow:none;margin-bottom:9px;align-items:flex-start">'
      + '<div class="grow"><b>' + esc(u.name || "—") + '</b>'
      + '<p>ID ' + u.id + (u.username ? ' · @' + esc(u.username) : '')
      + '<br>ব্যালান্স 🪙 ' + fmt(u.balance) + ' · মোট আয় 🪙 ' + fmt(u.earned)
      + (u.banned ? ' · ⛔ ব্যান' : '')
      + (u.created ? '<br>যোগ দিয়েছে: ' + new Date(u.created*1000).toLocaleString("bn-BD") : '')
      + '</p><div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">'
      + admBtn("+১০০", "adminAdjust(" + u.id + ",100)", 1)
      + admBtn("−১০০", "adminAdjust(" + u.id + ",-100)", 1)
      + admBtn("পরিমাণ দাও", "adminAdjustPrompt(" + u.id + ")", 1)
      + admBtn("ট্রান্সফার", "adminTransfer(" + u.id + ")", 1)
      + admBtn(u.banned ? "আনব্যান" : "ব্যান", "adminBan(" + u.id + "," + (u.banned?0:1) + ")")
      + '</div></div></div>';
  }
  var byStatus = Object.keys(st.campaigns_by_status || {}).map(function(k){
    return (statusNames[k] || k) + " " + st.campaigns_by_status[k];
  }).join(" · ");
  var payments = (d.payments || []).length ? d.payments.map(function(pay){
      return '<div class="row-card" style="box-shadow:none;margin-bottom:9px"><div class="grow"><b>'
        + esc(pay.user_name || ("ID " + pay.user_id)) + '</b><p>⭐ ' + pay.stars
        + ' Stars → 🪙 ' + fmt(pay.coins) + ' · '
        + new Date(pay.at*1000).toLocaleString("bn-BD") + '</p></div></div>';
    }).join("") : '<p class="note">এখনো কোনো Stars পেমেন্ট হয়নি।</p>';
  var promosHtml = (d.promos || []).length ? d.promos.map(function(pr){
      return '<div class="row-card" style="box-shadow:none;margin-bottom:9px"><div class="grow"><b>'
        + esc(pr.code) + '</b><p>🪙 ' + pr.coins + ' · ব্যবহৃত ' + pr.used + '/' + pr.max_uses
        + ' · ' + (pr.active ? "▶️ চালু" : "⏸ বন্ধ") + '</p>'
        + '<div style="display:flex;gap:6px;margin-top:6px">'
        + admBtn(pr.active ? "বন্ধ করো" : "চালু করো", "adminPromo('" + esc(pr.code) + "','toggle')", 1)
        + admBtn("🗑 মুছো", "adminPromo('" + esc(pr.code) + "','delete')")
        + '</div></div></div>';
    }).join("") : '<p class="note">কোনো প্রোমো কোড নেই।</p>';

  openSheet('<h3>🛠 অ্যাডমিন প্যানেল</h3><p>তুমি অ্যাডমিন হিসেবে যাচাই হয়েছো। '
    + 'সব সংখ্যা সার্ভার থেকে সরাসরি আসে।</p>'
    + '<button class="btn btn-blue" onclick="openAdmin()">🔄 রিফ্রেশ</button>'
    + '<div class="stats" style="margin:14px 0">'
    + '<div class="stat"><b class="num">' + fmt(st.users) + '</b><span>ব্যবহারকারী</span></div>'
    + '<div class="stat"><b class="num">' + fmt(st.coins) + '</b><span>মোট Joy Coin</span></div>'
    + '<div class="stat"><b class="num">⭐ ' + fmt(st.stars) + '</b><span>Stars আয়</span></div></div>'
    + '<p class="note">ক্যাম্পেইন: ' + (byStatus || "নেই")
    + '<br>টাস্ক: চালু ' + st.tasks_active + ' / মোট ' + st.tasks
    + ' · টাস্ক সম্পন্ন: আজ ' + st.completions_today + ' / মোট ' + st.completions
    + '<br>📺 বিজ্ঞাপন দেখেছে আজ: ' + (st.ad_today || 0) + ' বার · কয়েন গেছে 🪙 ' + (st.ad_coins_today || 0)
    + '</p>'

    + '<details class="adm-sec"><summary>📣 সব ক্যাম্পেইন (' + d.campaigns.length + ')</summary>'
    + (d.campaigns.length ? d.campaigns.map(campRow).join("")
       : '<p class="note">এখনো কোনো ক্যাম্পেইন নেই। কেউ প্রমোশন কিনলে এখানে দেখাবে।</p>')

    + '</details><details class="adm-sec"><summary>✅ সব টাস্ক (' + d.tasks.length + ')</summary>'
    + '<p class="note">তোমার চ্যানেলের টাস্কসহ সব টাস্ক এখানে — এডিট/বন্ধ/মুছতে পারো।</p>'
    + d.tasks.map(taskRowAdm).join("")
    + '<label class="f">নতুন টাস্ক যোগ করো (নিজের চ্যানেলের জন্য ফ্রি)</label>'
    + '<input class="inp" id="new-task-title" placeholder="টাস্কের নাম, যেমন: আমার চ্যানেলে যোগ দাও">'
    + '<input class="inp" id="new-task-link" placeholder="লিংক https://t.me/yourchannel" style="margin-top:8px">'
    + '<div style="display:flex;gap:8px;margin-top:8px">'
    + '<select class="inp" id="new-task-type" style="flex:1">'
    + '<option value="sub">সাবস্ক্রাইবার</option><option value="join">গ্রুপ মেম্বার</option>'
    + '<option value="view">পোস্ট ভিউ</option><option value="react">রিঅ্যাকশন</option>'
    + '<option value="bot">বট স্টার্ট</option></select>'
    + '<input class="inp num" id="new-task-reward" type="number" value="10" style="flex:1" placeholder="কয়েন"></div>'
    + '<button class="btn btn-blue" style="margin-top:10px" onclick="adminCreateTask()">টাস্ক যোগ করো</button>'

    + '</details><details class="adm-sec"><summary>🪙 কয়েন ট্রান্সফার</summary>'
    + '<p class="note">একজনকে পাঠাতে 👥 ইউজার তালিকায় তার নামের পাশে '
    + '"ট্রান্সফার" চাপো। সবাইকে একসাথে পাঠাতে নিচে পরিমাণ দাও — কয়েন '
    + 'তোমার অ্যাডমিন ব্যালান্স থেকে যাবে, ব্যান করা ইউজার পাবে না, '
    + 'তুমি নিজেও পাবে না।</p>'
    + '<label class="f">সব ইউজারকে একসাথে — প্রতি জন কত কয়েন?</label>'
    + '<input class="inp num" id="adm-transfer-all-amount" type="number" '
    + 'value="100" min="1" oninput="admTransferAllPreview()">'
    + '<p class="note" id="adm-transfer-all-preview"></p>'
    + '<button class="btn btn-blue" id="adm-transfer-all-btn" '
    + 'style="margin-top:10px" onclick="adminTransferAll()">'
    + '👥 সবাইকে পাঠাও</button>'

    + '</details><details class="adm-sec"><summary>👥 ইউজার</summary>'
    + '<div id="adm-users">' + d.users.map(userRow).join("") + '</div>'
    + '<label class="f">ইউজার খোঁজো (নাম / username / ID)</label>'
    + '<input class="inp" id="adm-q" placeholder="খুঁজতে লিখো…">'
    + '<button class="btn btn-blue" style="margin-top:10px" onclick="adminSearch()">খোঁজো</button>'

    + '</details><details class="adm-sec"><summary>💸 উত্তোলনের আবেদন ('
    + (st.sales_pending || 0) + ' pending · $'
    + ((st.sales_pending_usd_cents || 0)/100).toFixed(2) + ')</summary>'
    + '<p class="note">ইউজার উত্তোলন চাইলে এখানে আসবে — কয়েন hold করা থাকে। '
    + 'USDT পাঠিয়ে "Paid" দাও, না দিলে "ফেরত" দিলে কয়েন ইউজারের কাছে ফিরে যাবে। '
    + 'মোট Paid: $' + ((st.sales_paid_usd_cents || 0)/100).toFixed(2) + '</p>'
    + ((d.sales || []).length ? d.sales.map(function(x){
        var btns = x.status === "pending"
          ? '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">'
            + admBtn("✅ Paid", "adminSale(" + x.id + ",'paid')", 1)
            + admBtn("↩️ ফেরত", "adminSale(" + x.id + ",'reject')")
            + '</div>' : "";
        return '<div class="row-card" style="box-shadow:none;margin-bottom:9px;align-items:flex-start"><div class="grow"><b>#'
          + x.id + ' · ' + esc(x.user_name || ("ID " + x.user_id))
          + (x.user_username ? ' @' + esc(x.user_username) : '') + '</b>'
          + '<p>🪙 ' + fmt(x.coins) + ' = $' + (x.usd_cents/100).toFixed(2)
          + ' · ' + (x.status === "pending" ? "⏳ pending" : x.status === "paid" ? "✅ paid" : "↩️ refunded")
          + '<br>' + esc(x.provider) + ' · ' + esc(x.network)
          + '<br><span class="num" style="word-break:break-all">' + esc(x.address) + '</span>'
          + '<br>ID ' + x.user_id + ' · ' + new Date(x.created*1000).toLocaleString("bn-BD")
          + '</p>' + btns + '</div></div>';
      }).join("") : '<p class="note">এখনো কোনো উত্তোলনের আবেদন আসেনি।</p>')
    + '</details><details class="adm-sec"><summary>⭐ Stars পেমেন্ট</summary>'
    + '<p class="note">Stars তোমার বটের Telegram ব্যালান্সে জমা হয় (BotFather থেকে দেখা/তোলা যায়)।</p>'
    + payments

    + '</details><details class="adm-sec"><summary>🎟 প্রোমো কোড</summary>' + promosHtml
    + '<input class="inp" id="new-promo-code" placeholder="নতুন কোড, যেমন JOY100">'
    + '<div style="display:flex;gap:8px;margin-top:8px">'
    + '<input class="inp num" id="new-promo-coins" type="number" value="50" style="flex:1" placeholder="কয়েন">'
    + '<input class="inp num" id="new-promo-uses" type="number" value="1000" style="flex:1" placeholder="কতজন"></div>'
    + '<button class="btn btn-blue" style="margin-top:10px" onclick="adminCreatePromo()">প্রোমো কোড বানাও</button>'

    + '</details><details class="adm-sec"><summary>🎟️ দৈনিক code</summary>'
    + dailyCodeAdminHtml(d)
    + '</details><details class="adm-sec"><summary>💌 দৈনিক সুন্দর মেসেজ</summary>'
    + dailyMsgAdminHtml(d)
    + '</details><details class="adm-sec"><summary>🎁 Giveaway ভোট ('
    + ((d.giveaways||[]).length) + ')</summary>' + giveawayAdminHtml(d)

    + '</details><details class="adm-sec"><summary>📢 ঘোষণা পাঠান</summary><label class="f">সব ব্যবহারকারীকে ঘোষণা পাঠান</label>'
    + '<input class="inp" id="adm-msg" placeholder="ঘোষণার বার্তা লিখুন…">'
    + '<button class="btn btn-blue" style="margin-top:12px" onclick="broadcast()">বট দিয়ে পাঠান</button>'
    + '</details><details class="adm-sec"><summary>⚙️ সেটিংস</summary>' + settingsForm() + '</details>'
    + '<button class="btn" style="width:100%;color:var(--muted)" onclick="closeSheet()">বন্ধ করুন</button>');
  window._admUserRow = userRow;
  admTransferAllPreview(true);
}
/* ── 🎟️ দৈনিক promo code (channel-এ অটো পোস্ট) ── */
function dailyCodeAdminHtml(d){
  var dc = (d.stats && d.stats.daily_code) || {};
  var st = d.settings || {};
  var h = '<p class="note">প্রতিদিন সকাল ৮টা–দুপুর ১২টার মধ্যে যেকোনো random সময়ে (প্রতিদিন আলাদা) '
    + 'নতুন code নিজে থেকে বানিয়ে @joygramofficial channel-এ পোস্ট হবে। '
    + 'আজকের নির্ধারিত সময়: সকাল ' + ((dc.target_time) || '—') + 'টা নাগাদ। '
    + 'মেয়াদ সেই দিন রাত ১২টা পর্যন্ত। বিজ্ঞাপন দেখলে ' + (st.daily_code_coins == null ? 100 : st.daily_code_coins)
    + ' coin, বিজ্ঞাপন না এলে অর্ধেক। চালু/বন্ধ ও coin বদলাতে নিচে ⚙️ সেটিংসে যাও।</p>';
  if (dc.code) {
    h += '<p class="note">আজকের code: <b class="num">' + esc(dc.code) + '</b>'
      + '<br>মেয়াদ শেষ: আজ রাত ১২টা (ঢাকা)'
      + '<br>এখন পর্যন্ত নিয়েছে: <b class="num">' + (dc.redeemed || 0) + '</b> জন'
      + (dc.link ? '<br>পোস্ট: <a href="' + esc(dc.link) + '" target="_blank">' + esc(dc.link) + '</a>' : '<br>পোস্ট এখনো যায়নি')
      + '</p>';
  } else {
    h += '<p class="note">আজকের code এখনো বানানো হয়নি।</p>';
  }
  h += '<button class="btn btn-blue" style="margin-top:10px" onclick="adminDailyCodePost()">🎟️ এখনই নতুন code পোস্ট করো</button>';
  return h;
}
function adminDailyCodePost(){
  if (!confirm("নতুন দৈনিক code বানিয়ে channel-এ পোস্ট যাবে। আগের আজকের code থাকলে সেটা বন্ধ হয়ে যাবে। নিশ্চিত?")) return;
  apiCall("/api/admin/daily-code", {action:"post_now"}).then(function(d){
    if (d && d.ok) { toast("🎟️ Code পোস্ট হয়েছে: " + d.code); openAdmin(); }
    else toast((d && d.error) || "পোস্ট হয়নি");
  });
}
/* ── 💌 দৈনিক সুন্দর মেসেজ (bn+en, code ছাড়া) ── */
function dailyMsgAdminHtml(d){
  var dm = (d.stats && d.stats.daily_msg) || {};
  var st = d.settings || {};
  var h = '<p class="note">প্রতিদিন সকাল ' + (dm.hour == null ? 8 : dm.hour)
    + 'টা–দুপুর ' + (dm.hour_end == null ? 12 : dm.hour_end)
    + 'টার মধ্যে random সময়ে (একেক দিন একেক সময়) সব user-কে একটা করে '
    + 'সুন্দর বাংলা+ইংরেজি মেসেজ যাবে, প্রতিদিন নতুন লেখা ('
    + (dm.pool_size || 32) + 'টা লেখা ঘুরবে)। আজকের নির্ধারিত সময়: '
    + ((dm.target_times || []).join(", ") || "—")
    + '। সন্ধ্যার reminder-এর সঙ্গে মিলিয়ে দিনে মোট একটাই প্রচারণামূলক মেসেজ যাবে। '
    + 'নতুন task/campaign এলে আলাদা করে সঙ্গে সঙ্গে খবর যাবে। '
    + 'চালু/বন্ধ, সংখ্যা ও সময় বদলাতে নিচে ⚙️ সেটিংসে যাও।</p>';
  (dm.preview || []).forEach(function(t, i){
    h += '<p class="note" style="white-space:pre-wrap;border:1px solid var(--border);'
      + 'border-radius:10px;padding:10px">আজকের মেসেজের preview:\n' + esc(t) + '</p>';
  });
  h += '<button class="btn btn-blue" style="margin-top:10px" onclick="adminDailyMsgTest()">💌 এখনই test পাঠাও (শুধু আমাকে)</button>';
  return h;
}
function adminDailyMsgTest(){
  apiCall("/api/admin/daily-msg", {action:"test"}).then(function(d){
    if (d && d.ok) toast("💌 Test মেসেজ পাঠানো হয়েছে, বটে দেখো");
    else toast((d && d.error) || "Test মেসেজ যায়নি");
  });
}
/* ── 🎁 Giveaway ভোট (channel পোস্টে username বাটন) ── */
function giveawayAdminHtml(d){
  var h = '<p class="note">Channel-এ giveaway ভোটের পোস্ট যাবে — এক ID এক ভোট, '
    + 'ভোট দিতে channel-এ join আবশ্যক। পোস্টে লেখা থাকবে admin চাইলে কারো ভোট '
    + 'বাড়িয়ে/কমিয়ে দিতে পারবেন।</p>';
  if (d.stats && d.stats.ga_demo_err)
    h += '<p class="note" style="color:#ff8a8a">⚠️ Demo পোস্টে সমস্যা: '
      + esc(d.stats.ga_demo_err) + ' — বট channel-এর admin আছে কিনা দেখো।</p>';
  (d.giveaways||[]).forEach(function(g){
    var ranked = (g.candidates||[]).slice().sort(function(a,b){return b.votes-a.votes;});
    h += '<div class="row-card" style="box-shadow:none;margin-bottom:9px;align-items:flex-start">'
      + '<div class="grow"><b>' + (g.is_demo ? '🧪 DEMO · ' : '🎁 ') + esc(g.title) + '</b>'
      + '<p>🏆 ' + esc(g.prize) + ' · '
      + (g.status === 'open' ? '▶️ ভোট চলছে' : g.status === 'closed' ? '⏹ বন্ধ' : '📝 draft')
      + (g.ends_at ? '<br>⏰ শেষ: ' + new Date(g.ends_at*1000).toLocaleString("bn-BD") : '')
      + (g.link ? '<br><a href="' + esc(g.link) + '" target="_blank">' + esc(g.link) + '</a>' : '')
      + '</p>';
    ranked.forEach(function(cd, i){
      h += '<p>' + (i===0 && cd.votes>0 ? '🥇 ' : '') + '@' + esc(cd.username)
        + ' — <b>' + cd.votes + '</b> ভোট'
        + (cd.adjust ? ' (admin ' + (cd.adjust>0?'+':'') + cd.adjust + ')' : '')
        + '</p><div style="display:flex;gap:6px;flex-wrap:wrap;margin:2px 0 8px">'
        + admBtn("+১০ ভোট", "adminGaAdjust(" + g.id + "," + cd.id + ",10)", 1)
        + admBtn("−১০ ভোট", "adminGaAdjust(" + g.id + "," + cd.id + ",-10)", 1)
        + admBtn("পরিমাণ দাও", "adminGaAdjustPrompt(" + g.id + "," + cd.id + ")", 1)
        + admBtn("🗑 প্রার্থী মুছো", "adminGaRemoveCand(" + g.id + "," + cd.id + ")")
        + '</div>';
    });
    h += '<input class="inp" id="ga-cands-' + g.id + '" '
      + 'placeholder="প্রার্থী username, যেমন: @name1 @name2">'
      + '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px">'
      + admBtn("➕ প্রার্থী যোগ করো", "adminGaAddCands(" + g.id + ")", 1)
      + admBtn("📢 Channel-এ পোস্ট করো", "adminGaPost(" + g.id + ")", 1)
      + (g.status === 'open'
          ? admBtn("⏹ ভোট বন্ধ করো", "adminGaAction(" + g.id + ",'close')", 1)
          : admBtn("▶️ ভোট চালু করো", "adminGaAction(" + g.id + ",'open')", 1))
      + admBtn("🏆 ফলাফল পোস্ট করো", "adminGaResult(" + g.id + ")", 1)
      + admBtn("🗑 Giveaway মুছো", "adminGaDelete(" + g.id + ")")
      + '</div></div></div>';
  });
  h += '<label class="f">নতুন giveaway বানাও</label>'
    + '<input class="inp" id="ga-new-title" placeholder="শিরোনাম, যেমন: 200 Stars Giveaway">'
    + '<input class="inp" id="ga-new-prize" placeholder="পুরস্কার, যেমন: 200 ⭐ Stars" style="margin-top:8px">'
    + '<label class="f">ভোট শেষের সময়</label>'
    + '<input class="inp" id="ga-new-ends" type="datetime-local">'
    + '<button class="btn btn-blue" style="margin-top:10px" onclick="adminGaCreate()">🎁 Giveaway বানাও</button>'
    + '<p class="note">বানানোর পর প্রার্থী username যোগ করে "Channel-এ পোস্ট করো" চাপলেই ভোট শুরু। '
    + 'পুরস্কার তুমি নিজে Telegram থেকে Stars gift পাঠাবে।</p>';
  return h;
}
function adminGaCall(body, okMsg){
  apiCall("/api/admin/giveaway", body).then(function(d){
    toast(d.ok ? (okMsg + (d.link ? " " + d.link : "")) : (d.error || "হয়নি"));
    openAdmin();
  }).catch(function(){ toast("সার্ভারে পৌঁছানো যাচ্ছে না"); });
}
function adminGaCreate(){
  var ends = document.getElementById("ga-new-ends").value;
  adminGaCall({action:"create",
    title: document.getElementById("ga-new-title").value,
    prize: document.getElementById("ga-new-prize").value,
    ends_at: ends ? Math.floor(new Date(ends).getTime()/1000) : 0},
    "🎁 Giveaway তৈরি ✅ এবার প্রার্থী যোগ করো");
}
function adminGaAddCands(gid){
  adminGaCall({action:"add_candidates", giveaway_id:gid,
    usernames: document.getElementById("ga-cands-" + gid).value},
    "✅ প্রার্থী যোগ হয়েছে");
}
function adminGaRemoveCand(gid, cid){
  if (!confirm("এই প্রার্থী ও তার ভোট মুছে যাবে। নিশ্চিত?")) return;
  adminGaCall({action:"remove_candidate", giveaway_id:gid, candidate_id:cid}, "🗑 মুছা হয়েছে");
}
function adminGaAction(gid, action){
  adminGaCall({action:action, giveaway_id:gid},
    action === "open" ? "▶️ ভোট চালু" : "⏹ ভোট বন্ধ");
}
function adminGaPost(gid){
  if (!confirm("Channel-এ giveaway পোস্ট যাবে ও ভোট চালু হবে। নিশ্চিত?")) return;
  adminGaCall({action:"post", giveaway_id:gid}, "📢 পোস্ট গেছে ✅");
}
function adminGaResult(gid){
  if (!confirm("ভোট বন্ধ হয়ে ফলাফল channel-এ পোস্ট হবে। নিশ্চিত?")) return;
  adminGaCall({action:"result_post", giveaway_id:gid}, "🏆 ফলাফল পোস্ট গেছে ✅");
}
function adminGaDelete(gid){
  if (!confirm("Giveaway, তার channel পোস্ট ও সব ভোট মুছে যাবে। নিশ্চিত?")) return;
  adminGaCall({action:"delete", giveaway_id:gid}, "🗑 মুছা হয়েছে");
}
function adminGaAdjust(gid, cid, delta){
  adminGaCall({action:"adjust", giveaway_id:gid, candidate_id:cid, delta:delta},
    "✅ ভোট " + (delta > 0 ? "+" : "") + delta + " হয়েছে, পোস্ট update হয়েছে");
}
function adminGaAdjustPrompt(gid, cid){
  var v = prompt("কত ভোট বাড়াবে/কমাবে? বাড়াতে 50, কমাতে -50 লিখো:");
  if (v === null) return;
  var delta = parseInt(v, 10);
  if (!delta) { toast("ঠিক সংখ্যা দাও"); return; }
  adminGaAdjust(gid, cid, delta);
}
function adminSale(id, action){
  if (!confirm(action === "paid"
      ? "USDT পাঠানো হয়ে গেছে? Paid করলে আবেদন শেষ হবে।"
      : "আবেদন ফেরত দেবে? hold করা কয়েন ইউজারের ব্যালান্সে ফিরে যাবে।")) return;
  apiCall("/api/admin/sale", {sale_id:id, action:action})
    .then(function(d){ toast(d.ok ? (action === "paid" ? "Paid ✅ ইউজার মেসেজ পেয়েছে" : "ফেরত গেছে ↩️ ইউজার মেসেজ পেয়েছে") : (d.error || "হয়নি")); openAdmin(); });
}
function adminDecide(id, approve){
  apiCall(approve ? "/api/admin/approve" : "/api/admin/reject", {campaign_id:id})
    .then(function(d){ toast(d.ok ? (approve ? "অনুমোদিত হয়েছে ✅" : "বাতিল, Joy Coin ফেরত গেছে") : (d.error || "হয়নি")); openAdmin(); });
}
function adminCampaign(id, action){
  if ((action === "cancel" || action === "delete")
      && !confirm(action === "delete" ? "ক্যাম্পেইন মুছে ফেলবে? বাকি কয়েন মালিক ফেরত পাবে।"
                                      : "বাতিল করে বাকি কয়েন মালিককে ফেরত দেবে?")) return;
  apiCall("/api/admin/campaign", {campaign_id:id, action:action})
    .then(function(d){ toast(d.ok ? "হয়ে গেছে ✅" : (d.error || "হয়নি")); openAdmin(); });
}
function adminEditCampaign(id){
  var c = (ADM.campaigns || []).find(function(x){ return x.id === id; }); if (!c) return;
  var link = prompt("নতুন লিংক:", c.link); if (link === null) return;
  var qty = parseInt(prompt("মোট পরিমাণ (এখন " + c.qty + ", সম্পন্ন " + c.done + "):", c.qty));
  if (!qty) return;
  var reward = parseInt(prompt("প্রতি জনে ইউজার পাবে (কয়েন):", c.unit_reward || 10));
  if (!reward) return;
  apiCall("/api/admin/campaign", {campaign_id:id, action:"edit",
    link:link.trim(), qty:qty, reward:reward})
    .then(function(d){ toast(d.ok ? "এডিট হয়েছে ✅" : (d.error || "হয়নি")); openAdmin(); });
}
function adminTask(id, action){
  if (action === "delete" && !confirm("টাস্কটা মুছে ফেলবে?")) return;
  apiCall("/api/admin/task", {task_id:id, action:action})
    .then(function(d){ toast(d.ok ? "হয়ে গেছে ✅" : (d.error || "হয়নি")); openAdmin(); });
}
function adminEditTask(id){
  var t = (ADM.tasks || []).find(function(x){ return x.id === id; }); if (!t) return;
  var title = prompt("টাস্কের নাম:", t.title); if (title === null) return;
  var link = prompt("লিংক:", t.link || ""); if (link === null) return;
  var reward = parseInt(prompt("রিওয়ার্ড (কয়েন):", t.reward));
  if (isNaN(reward)) return;
  apiCall("/api/admin/task", {task_id:id, action:"edit",
    title:title.trim(), link:link.trim(), reward:reward})
    .then(function(d){ toast(d.ok ? "এডিট হয়েছে ✅" : (d.error || "হয়নি")); openAdmin(); });
}
function adminCreateTask(){
  apiCall("/api/admin/task", {action:"create",
    title:$("new-task-title").value.trim(), link:$("new-task-link").value.trim(),
    type:$("new-task-type").value, reward:parseInt($("new-task-reward").value) || 0})
    .then(function(d){ toast(d.ok ? "টাস্ক যোগ হয়েছে ✅" : (d.error || "হয়নি")); openAdmin(); });
}
function adminPromo(code, action){
  if (action === "delete" && !confirm("প্রোমো কোড মুছে ফেলবে?")) return;
  apiCall("/api/admin/promo", {code:code, action:action})
    .then(function(d){ toast(d.ok ? "হয়ে গেছে ✅" : (d.error || "হয়নি")); openAdmin(); });
}
function adminCreatePromo(){
  apiCall("/api/admin/promo", {code:$("new-promo-code").value.trim(),
    coins:parseInt($("new-promo-coins").value) || 0,
    max_uses:parseInt($("new-promo-uses").value) || 1000})
    .then(function(d){ toast(d.ok ? "প্রোমো কোড তৈরি ✅" : (d.error || "হয়নি")); openAdmin(); });
}
function adminSearch(){
  apiCall("/api/admin/users?q=" + encodeURIComponent($("adm-q").value.trim()))
    .then(function(d){
      $("adm-users").innerHTML = (d.users && d.users.length)
        ? d.users.map(window._admUserRow).join("")
        : '<p class="note">কাউকে পাওয়া যায়নি।</p>';
    });
}
function adminAdjust(id, amount){
  apiCall("/api/admin/adjust", {user_id:id, amount:amount})
    .then(function(d){ toast(d.ok ? "হয়ে গেছে ✅" : (d.error || "হয়নি")); openAdmin(); });
}
function adminAdjustPrompt(id){
  var amt = parseInt(prompt("কত কয়েন যোগ (+) বা কাটবে (−)? যেমন 50 বা -50", "50"));
  if (!amt) return;
  adminAdjust(id, amt);
}
function adminTransfer(id){
  var amt = parseInt(prompt("কত Joy Coin পাঠাবে? (তোমার অ্যাডমিন ব্যালান্স থেকে যাবে)", "100"));
  if (!amt || amt <= 0) return;
  apiCall("/api/admin/transfer", {user_id:id, amount:amt})
    .then(function(d){ toast(d.ok ? "ট্রান্সফার হয়েছে ✅" : (d.error || "হয়নি")); openAdmin(); });
}
var _transferAllKey = "";
function admTransferAllPreview(keepKey){
  var inp = $("adm-transfer-all-amount"), pv = $("adm-transfer-all-preview");
  if (!inp || !pv || !ADM) return;
  if (!keepKey) _transferAllKey = "";
  var amt = parseInt(inp.value) || 0;
  var n = (ADM.stats && ADM.stats.transfer_recipients) || 0;
  var bal = (ADM.stats && ADM.stats.admin_balance) || 0;
  var total = amt * n;
  pv.textContent = amt > 0
    ? (fmt(n) + " জন × 🪙 " + fmt(amt) + " = মোট 🪙 " + fmt(total)
       + " যাবে · তোমার অ্যাডমিন ব্যালান্স 🪙 " + fmt(bal)
       + (total > bal ? " · ⚠️ ব্যালান্স কম, পাঠানো যাবে না" : ""))
    : "প্রতি জন কত কয়েন পাবে, পরিমাণ দাও";
  var btn = $("adm-transfer-all-btn");
  if (btn) btn.disabled = !(amt > 0 && n > 0 && total <= bal);
}
function adminTransferAll(){
  var inp = $("adm-transfer-all-amount"), btn = $("adm-transfer-all-btn");
  var amt = parseInt(inp && inp.value) || 0;
  var n = (ADM && ADM.stats && ADM.stats.transfer_recipients) || 0;
  var bal = (ADM && ADM.stats && ADM.stats.admin_balance) || 0;
  if (amt <= 0 || n <= 0) { toast("পরিমাণ ঠিক করে দাও"); return; }
  if (amt * n > bal) { toast("অ্যাডমিন ব্যালান্সে যথেষ্ট কয়েন নেই"); return; }
  if (!confirm("সব ইউজারকে একসাথে পাঠাবে?\n\n" + fmt(n) + " জন × 🪙 "
      + fmt(amt) + " = মোট 🪙 " + fmt(amt * n)
      + "\nতোমার অ্যাডমিন ব্যালান্স থেকে যাবে।")) return;
  if (!_transferAllKey)
    _transferAllKey = "ta-" + Date.now() + "-"
      + Math.random().toString(36).slice(2, 10);
  if (btn) btn.disabled = true;
  apiCall("/api/admin/transfer-all",
          {amount: amt, idempotency_key: _transferAllKey})
    .then(function(d){
      if (d.ok) {
        _transferAllKey = "";
        toast("✅ " + fmt(d.recipients) + " জনকে 🪙 " + fmt(d.amount_each)
              + " করে পাঠানো হয়েছে (মোট 🪙 " + fmt(d.total) + ")");
        openAdmin();
      } else {
        toast(d.error || "হয়নি");
        if (btn) btn.disabled = false;
      }
    })
    .catch(function(){
      toast("সার্ভারে পৌঁছানো যাচ্ছে না — আবার চাপলে একই পাঠানো আবার যাবে না");
      if (btn) btn.disabled = false;
    });
}
function adminBan(id, banned){
  apiCall("/api/admin/ban", {user_id:id, banned:!!banned})
    .then(function(d){ toast(d.ok ? (banned ? "ব্যান করা হয়েছে" : "আনব্যান করা হয়েছে") : (d.error || "হয়নি")); openAdmin(); });
}

function settingsForm(){
  var st = SERVER_SETTINGS;
  if (!st) return '<p class="note">সেটিংস লোড হয়নি — রিফ্রেশ করো।</p>';
  function row(id, label, val){
    return '<label class="f">' + label + '</label>'
      + '<input class="inp num" id="' + id + '" type="number" value="' + val + '">';
  }
  var typeNames = {sub:"সাবস্ক্রাইবার", join:"গ্রুপ মেম্বার", view:"পোস্ট ভিউ",
                   react:"রিঅ্যাকশন", bot:"বট স্টার্ট"};
  var html = '<h3 style="margin-top:18px">⚙️ অ্যাপের সেটিংস (সার্ভার)</h3>'
    + '<p class="note">এখানে বদলালে সব ইউজারের জন্য সঙ্গে সঙ্গে প্রযোজ্য হবে।</p>'
    + row("set-daily","দৈনিক বোনাস (বিজ্ঞাপন দেখলে, Joy Coin)", st.daily_bonus)
    + row("set-dailyStreak","৭ দিনের স্ট্রিক বোনাস (বিজ্ঞাপন দেখলে)", st.daily_streak_bonus)
    + row("set-spinMin","স্পিনে সর্বনিম্ন কয়েন (বিজ্ঞাপন দেখলে)", st.spin_min)
    + row("set-spinMax","স্পিনে সর্বোচ্চ কয়েন (বিজ্ঞাপন দেখলে)", st.spin_max)
    + row("set-dailyNoAd","দৈনিক বোনাস — বিজ্ঞাপন না আসলে (কম)", st.daily_bonus_noad == null ? 5 : st.daily_bonus_noad)
    + row("set-dailyStreakNoAd","৭ দিনের স্ট্রিক — বিজ্ঞাপন না আসলে (কম)", st.daily_streak_bonus_noad == null ? 30 : st.daily_streak_bonus_noad)
    + row("set-spinMinNoAd","স্পিন সর্বনিম্ন — বিজ্ঞাপন না আসলে (কম)", st.spin_min_noad == null ? 2 : st.spin_min_noad)
    + row("set-spinMaxNoAd","স্পিন সর্বোচ্চ — বিজ্ঞাপন না আসলে (কম)", st.spin_max_noad == null ? 8 : st.spin_max_noad)
    + row("set-promoNoAdPct","প্রোমো কোড — বিজ্ঞাপন না আসলে কত % পাবে", st.promo_noad_pct == null ? 50 : st.promo_noad_pct)
    + row("set-extraSpinLimit","🎡 বিজ্ঞাপন দেখে extra spin — দিনে সর্বোচ্চ কয়টা (0 = বন্ধ)", st.extra_spin_daily_limit == null ? 3 : st.extra_spin_daily_limit)
    + row("set-secondDailyEnabled","🎁 দ্বিতীয় daily bonus চালু (১) / বন্ধ (০)", st.second_daily_enabled == null ? 1 : st.second_daily_enabled)
    + row("set-secondDaily","🎁 দ্বিতীয় daily bonus — বিজ্ঞাপন দেখলে (Joy Coin)", st.second_daily_bonus == null ? 25 : st.second_daily_bonus)
    + row("set-secondDailyNoAd","🎁 দ্বিতীয় daily bonus — বিজ্ঞাপন না আসলে (কম)", st.second_daily_bonus_noad == null ? 5 : st.second_daily_bonus_noad)
    + row("set-streakSave","🔥 বিজ্ঞাপন দেখে streak বাঁচানো চালু (১) / বন্ধ (০)", st.streak_save_enabled == null ? 1 : st.streak_save_enabled)
    + row("set-taskDouble","✖️2 Task শেষে বিজ্ঞাপনে coin দ্বিগুণ চালু (১) / বন্ধ (০)", st.task_double_enabled == null ? 1 : st.task_double_enabled)
    + row("set-taskDoubleCap","✖️2 দ্বিগুণে সর্বোচ্চ কত coin", st.task_double_cap == null ? 100 : st.task_double_cap)
    + row("set-questEnabled","🎯 Daily quest চালু (১) / বন্ধ (০)", st.daily_quest_enabled == null ? 1 : st.daily_quest_enabled)
    + row("set-questAds","🎯 Daily quest — আজ কয়টা বিজ্ঞাপন দেখলে", st.daily_quest_ads == null ? 5 : st.daily_quest_ads)
    + row("set-questCoins","🎯 Daily quest বোনাস (Joy Coin)", st.daily_quest_coins == null ? 100 : st.daily_quest_coins)
    + row("set-tabSwitchAd","📺 Tab বদলালে মাঝে মাঝে অটো বিজ্ঞাপন চালু (১) / বন্ধ (০)", st.tab_switch_ad_enabled == null ? 1 : st.tab_switch_ad_enabled)
    + row("set-refBonus","রেফারেলে নতুন ইউজার পাবে (জয়েন বোনাস)", st.ref_join_bonus)
    + row("set-refFirstTask","বন্ধুর প্রথম টাস্কে রেফারার পাবে", st.ref_first_task_bonus)
    + row("set-commissionPct","রেফারেল কমিশন (%)", st.commission_pct)
    + row("set-commissionDays","কমিশন কত দিন চলবে (শুধু তুমি জানবে, ইউজার দেখবে না)", st.commission_days)
    + row("set-fee","দৈনিক ফি (সবার ব্যালান্স থেকে তোমার অ্যাকাউন্টে)", st.daily_fee)
    + row("set-holdDays","চ্যানেল/গ্রুপে কমপক্ষে থাকার দিন", st.hold_days)
    + row("set-qtyMin","প্রমোশনের সর্বনিম্ন পরিমাণ", st.qty_min)
    + row("set-qtyMax","প্রমোশনের সর্বোচ্চ পরিমাণ", st.qty_max)
    + row("set-promoMin","প্রোমো কোডে সর্বনিম্ন কয়েন", st.promo_min_coins)
    + row("set-promoMax","প্রোমো কোডে সর্বোচ্চ কয়েন", st.promo_max_coins)
    + row("set-promoUses","প্রোমো কোড সর্বোচ্চ কতজন নিতে পারবে", st.promo_max_uses);
  ["sub","join","view","react","bot"].forEach(function(t){
    html += row("set-reward-" + t, typeNames[t] + " — ইউজার কমপক্ষে পাবে", st.rewards[t])
          + row("set-margin-" + t, typeNames[t] + " — তোমার (কোম্পানির) ভাগ", st.margins[t]);
  });
  html += '<h3 style="margin-top:18px">📺 Adsgram বিজ্ঞাপন</h3>'
    + '<p class="note">Adsgram অ্যাকাউন্ট থেকে block ID বসালেই বিজ্ঞাপন চালু হবে। '
    + 'খালি রাখলে পুরোপুরি বন্ধ থাকবে, ইউজার কিছুই দেখবে না।</p>'
    + '<label class="f">Rewarded block ID (ক্লিক করে দেখে কয়েন)</label>'
    + '<input class="inp" id="set-adRewardBlock" value="' + esc(st.adsgram_reward_block_id || "")
    + '" placeholder="যেমন int-1234">'
    + '<label class="f">Interstitial block ID (অটো বিজ্ঞাপন)</label>'
    + '<input class="inp" id="set-adInterBlock" value="' + esc(st.adsgram_interstitial_block_id || "")
    + '" placeholder="যেমন int-5678">'
    + row("set-adCoins","একটা বিজ্ঞাপন দেখলে ইউজার পাবে (Joy Coin)", st.ad_reward_coins)
    + row("set-adLimit","দিনে সর্বোচ্চ কয়টা বিজ্ঞাপন দেখতে পারবে", st.ad_daily_limit)
    + row("set-adCooldown","দুই বিজ্ঞাপনের মাঝে অপেক্ষা (সেকেন্ড)", st.ad_cooldown_sec)
    + row("set-interCooldown","📺 অটো বিজ্ঞাপন (সব জায়গা মিলিয়ে) সর্বোচ্চ কত মিনিটে একবার (0 = বন্ধ)", st.interstitial_cooldown_min == null ? 3 : st.interstitial_cooldown_min)
    + row("set-adWatchEnabled","📺 সাপ্তাহিক Top Ad Watchers পুরস্কার চালু (১) / বন্ধ (০)", st.ad_watch_enabled == null ? 1 : st.ad_watch_enabled)
    + '<label class="f">📺 Top Ad Watchers পুরস্কার ১ম,২য়,৩য় (কমা দিয়ে)</label>'
    + '<input class="inp num" id="set-adWatchPrizes" value="'
    + (st.ad_watch_prizes || [1000,500,300]).join(",") + '">'
    + '<label class="f">📺 পুরস্কারের শর্ত — কমপক্ষে বিজ্ঞাপন ১ম,২য়,৩য় (কমা দিয়ে)</label>'
    + '<input class="inp num" id="set-adWatchMinAds" value="'
    + (st.ad_watch_min_ads || [100,50,30]).join(",") + '">';
  html += '<h3 style="margin-top:18px">💸 Joy Coin উত্তোলন (Withdraw)</h3>'
    + '<p class="note">ইউজার ওয়ালেট থেকে উত্তোলনের আবেদন করবে, কয়েন hold থাকবে। '
    + 'USDT পাঠিয়ে অ্যাডমিন প্যানেলের "উত্তোলনের আবেদন" থেকে Paid দেবে।</p>'
    + row("set-sellEnabled","উত্তোলন চালু (১) / বন্ধ (০)", st.sell_enabled == null ? 1 : st.sell_enabled)
    + row("set-sellRate","কত কয়েনে ১ ডলার (হার)", st.sell_coins_per_usd || 7500)
    + row("set-sellMin","ন্যূনতম উত্তোলন (কয়েন)", st.sell_min_coins || 15000)
    + '<h3 style="margin-top:18px">🔔 Reminder message</h3>'
    + '<p class="note">সন্ধ্যায় daily bonus / streak / নতুন task-এর খবর bot থেকে যাবে। একজন user দিনে সর্বোচ্চ ১টা message পাবে।</p>'
    + row("set-reminders","Reminder চালু (১) / বন্ধ (০)", st.reminders_enabled == null ? 1 : st.reminders_enabled)
    + '<h3 style="margin-top:18px">📢 Force-join channel gate</h3>'
    + '<p class="note">চালু থাকলে channel-এ join না করা user app খুলতে পারবে না। '
    + 'বটকে (@joygrom_bot) channel-এর admin করে রাখতে হবে, নাহলে gate কাজ করবে না '
    + '(তখন user আটকাবে না, app খুলবে — উপরে সতর্কতা দেখাবে)। তুমি নিজে কখনো আটকাবে না।</p>'
    + row("set-forceJoin","📢 Channel gate চালু (১) / বন্ধ (০)", st.force_join_enabled == null ? 1 : st.force_join_enabled)
    + '<label class="f">Channel username (@ ছাড়া)</label>'
    + '<input class="inp" id="set-forceJoinChannel" value="' + esc(st.force_join_channel || "joygramofficial")
    + '" placeholder="joygramofficial">'
    + '<h3 style="margin-top:18px">🎟️ দৈনিক promo code</h3>'
    + '<p class="note">প্রতিদিন নতুন code channel-এ পোস্ট হবে, মেয়াদ সেই দিন রাত ১২টা। '
    + 'বিজ্ঞাপন না এলে উপরের promo শতাংশ অনুযায়ী কম coin পাবে।</p>'
    + row("set-dailyCodeEnabled","🎟️ দৈনিক code চালু (১) / বন্ধ (০)", st.daily_code_enabled == null ? 1 : st.daily_code_enabled)
    + row("set-dailyCodeCoins","বিজ্ঞাপন দেখলে coin", st.daily_code_coins == null ? 100 : st.daily_code_coins)
    + row("set-dailyCodeHour","পোস্টের জানালা শুরু (ঢাকা, ঘণ্টা)", st.daily_code_hour == null ? 8 : st.daily_code_hour)
    + row("set-dailyCodeHourEnd","পোস্টের জানালা শেষ (ঢাকা, ঘণ্টা)", st.daily_code_hour_end == null ? 12 : st.daily_code_hour_end)
    + '<h3 style="margin-top:18px">💌 দৈনিক সুন্দর মেসেজ</h3>'
    + '<p class="note">সকালের জানালার মধ্যে random সময়ে প্রতিদিন নতুন bn+en মেসেজ। '
    + 'বেশি মেসেজে মানুষ বট block করে, তাই দিনে ১টাই ভালো।</p>'
    + row("set-dailyMsgEnabled","💌 দৈনিক মেসেজ চালু (১) / বন্ধ (০)", st.daily_msg_enabled == null ? 1 : st.daily_msg_enabled)
    + row("set-dailyMsgPerDay","দিনে কয়টা মেসেজ", st.daily_msg_per_day == null ? 1 : st.daily_msg_per_day)
    + row("set-dailyMsgHour","জানালা শুরু (ঢাকা, ঘণ্টা)", st.daily_msg_hour == null ? 8 : st.daily_msg_hour)
    + row("set-dailyMsgHourEnd","জানালা শেষ (ঢাকা, ঘণ্টা)", st.daily_msg_hour_end == null ? 12 : st.daily_msg_hour_end)
    + row("set-newTaskMsg","🆕 নতুন task এলে সবাইকে মেসেজ (১/০)", st.new_task_msg_enabled == null ? 1 : st.new_task_msg_enabled);
  html += '<label class="f">ইনভাইট মাইলস্টোন (প্রতি লাইনে: বন্ধুসংখ্যা=বোনাস)</label>'
    + '<textarea class="inp num" id="set-milestones" rows="4">'
    + st.milestones.map(function(m){ return m[0] + "=" + m[1]; }).join("\n") + '</textarea>'
    + '<label class="f">Stars প্যাকেজ (প্রতি লাইনে: Stars=কয়েন)</label>'
    + '<textarea class="inp num" id="set-packs" rows="4">'
    + st.stars_packs.map(function(pk){ return pk[0] + "=" + pk[1]; }).join("\n") + '</textarea>'
    + '<label class="f">সাপ্তাহিক লিডারবোর্ড পুরস্কার (কমা দিয়ে, ১ম থেকে)</label>'
    + '<input class="inp num" id="set-weekly" value="' + st.weekly_prizes.join(",") + '">'
    + '<label class="f">হোমে ঘোষণা (খালি রাখলে দেখাবে না)</label>'
    + '<input class="inp" id="set-announce" value="' + esc(st.announcement || "")
    + '" placeholder="ঘোষণা লিখুন…">'
    + '<button class="btn btn-blue" style="margin-top:12px" onclick="saveSettings()">সেটিংস সার্ভারে সেভ করুন</button>';
  return html;
}

function renderAdminDemo(){
  openSheet('<h3>অ্যাডমিন প্যানেল</h3><p>স্বাগতম মালিক 👑 এখান থেকে অ্যাপের সব সেটিংস বদলাতে পারবে।</p>'
    + '<div class="stats" style="margin:14px 0">'
    + '<div class="stat"><b class="num">—</b><span>ব্যবহারকারী (সার্ভার লাইভ হলে)</span></div>'
    + '<div class="stat"><b class="num" id="adm-pending">' + pending.length + '</b><span>অপেক্ষমাণ অর্ডার</span></div>'
    + '<div class="stat"><b class="num">—</b><span>আজকের টাস্ক</span></div></div>'
    + '<div id="adm-list">'
    + (pending.length ? pending.map(function(o,i){
        return '<div class="row-card" style="box-shadow:none;margin-bottom:9px"><div class="grow"><b>' + esc(o.target) + '</b><p>' + o.label + '</p></div>'
          + '<button class="btn btn-soft" style="min-height:38px;padding:6px 13px" onclick="approveOrder(' + i + ')">অনুমোদন</button></div>';
      }).join("") : '<p class="note">অনুমোদনের অপেক্ষায় কোনো অর্ডার নেই।</p>')
    + '</div>'
    + '</details><details class="adm-sec"><summary>📢 ঘোষণা পাঠান</summary><label class="f">সব ব্যবহারকারীকে ঘোষণা পাঠান</label>'
    + '<input class="inp" id="adm-msg" placeholder="ঘোষণার বার্তা লিখুন…">'
    + '<button class="btn btn-blue" style="margin-top:12px" onclick="broadcast()">বট দিয়ে পাঠান</button>'
    + '<button class="btn" style="width:100%;color:var(--muted)" onclick="closeSheet()">বন্ধ করুন</button>');
}
function approveOrder(i){
  pending.splice(i,1); haptic("success"); toast("অর্ডার অনুমোদিত হয়েছে"); renderAdminDemo();
}
function broadcast(){
  var m = $("adm-msg").value.trim();
  if (!m) { toast("আগে বার্তা লিখুন"); return; }
  if (tg && tg.initData) {
    apiCall("/api/admin/broadcast", {text:m}).then(function(d){
      toast(d.ok ? ("ঘোষণা গেছে " + d.sent + "/" + d.total + " জনকে 📣" + (d.truncated ? " (একবারে সর্বোচ্চ ৫০০)" : "")) : (d.error || "হয়নি"));
    });
  } else { closeSheet(); haptic("success"); toast("ঘোষণা পাঠানো হয়েছে: “" + m.slice(0,40) + "”"); }
}


