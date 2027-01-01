# Arrli Music Bot 🎧

*PLAY · ENJOY · TOGETHER*

Telegram Group Voice Chat အတွက် Music Bot ဖြစ်ပါတယ်။ `/play` နဲ့ အသံဖွင့်နိုင်ပြီး `/vplay` နဲ့ ဗီဒီယိုဖွင့်နိုင်ပါတယ်။ သီချင်းနာမည်၊ YouTube video link နဲ့ Telegram media ကို reply ထောက်ပြီး ဖွင့်နိုင်ပါတယ်။

## Android Termux မှာ Setup လုပ်ရန်

1. Telegram ရဲ့ [BotFather](https://t.me/BotFather) မှာ `/newbot` ပို့ပြီး Arrli bot တစ်ခုဖန်တီးပါ။ Bot token၊ [my.telegram.org](https://my.telegram.org) က API ID နဲ့ API hash၊ Voice Chat ဝင်ပေးမယ့် ပုံမှန် Telegram assistant account တစ်ခု လိုပါတယ်။
2. ZIP ကို Android ရဲ့ Downloads folder ထဲထားပါ။ Termux မှာ storage access မပေးရသေးရင် `termux-setup-storage` လုပ်ပါ။ Debian ထဲဝင်ပါ။

   ```sh
   proot-distro login debian --bind "$HOME/storage/downloads:/mnt"
   ```

   Debian မရှိသေးရင် Termux မှာ `pkg install proot-distro` နဲ့ `proot-distro install debian` ကို အရင် run ပါ။ Debian 12 နှင့်အထက်၊ 64-bit ARM သို့မဟုတ် x86-64 လိုအပ်ပါတယ်။

3. Debian ထဲမှာ ZIP ကို ဖြေပြီး setup လုပ်ပါ။

   ```sh
   apt-get update
   apt-get install -y unzip
   unzip -o /mnt/Arrli-Music-Bot.zip -d ~
   cd ~/Arrli-Music-Bot
   bash setup.sh
   bash start.sh
   ```

   Setup prompt မှာ BotFather token၊ API ID နဲ့ API hash ထည့်ပါ။ Assistant login မှာ `1` ရွေးပြီး QR နဲ့ဝင်နိုင်သလို `2` ရွေးပြီး ဖုန်းနံပါတ်နဲ့ login code သုံးနိုင်ပါတယ်။ QR login အတွက် Telegram app မှာ **Settings → Devices → Link Desktop Device** ကိုဖွင့်ပြီး QR scan လုပ်ပါ။ Token၊ login code၊ QR နဲ့ `assistant.session` ဖိုင်ကို ဘယ်သူ့ကိုမှ မပေးပါနဲ့။

4. Bot ကို Group ထဲထည့်ပြီး **Delete Messages** နဲ့ **Invite Users** permission ပေးပါ။ Group admin တစ်ယောက်က Voice Chat စဖွင့်ပြီး `/play song name` နဲ့ စမ်းပါ။

နောက်တစ်ခါ run ဖို့ Debian ထဲမှာ `cd ~/Arrli-Music-Bot && bash start.sh` ကို run ပါ။ Tunnel မလိုပါ။ Termux က ဆက် run နေဖို့ လိုပါတယ်။

## Commands

| Command | အသုံးပြုပုံ |
|---|---|
| `/start` | Welcome စာ၊ Bot status နဲ့ Buttons ပြမယ် |
| `/play song name` | သီချင်းရှာပြီး Voice Chat မှာ အသံဖွင့်မယ် |
| `/play YouTube link` | Link က အသံဖွင့်မယ် |
| `/play` ကို Telegram audio/video reply ထောက် | Media အသံကို stream လုပ်မယ် |
| `/vplay` ကို Video reply ထောက် | Video နဲ့ အသံ stream လုပ်မယ် |
| `/vplay song name or link` | Video ဖွင့်မယ် |
| `/queue` | Queue ကြည့်မယ် |
| `/pause`, `/resume`, `/loop`, `/skip`, `/stop` | Playback ထိန်းချုပ်မယ် |

Group တစ်ခုစီမှာ ကိုယ်ပိုင် Queue ရှိပါတယ်။ Queue ကို လက်ရှိ bot process ထဲမှာ ထားတဲ့အတွက် restart လုပ်ရင် reset ဖြစ်ပါတယ်။ Group admin ဒါမှမဟုတ် လက်ရှိသီချင်းတောင်းထားသူက playback ကို ထိန်းနိုင်ပါတယ်။

## Owner Setup

Bot စတင်ပြီးနောက် private chat မှာ `/id` ပို့ပြီး ကိုယ့် Telegram numeric ID ကို ရယူပါ။ Bot ကိုရပ်ပြီး Debian ထဲမှာ အောက်ပါ command ကို ကိုယ့် ID နဲ့ run ပါ။

```sh
bash start.sh owner YOUR_TELEGRAM_ID
bash start.sh
```

Owner ID သတ်မှတ်ပြီးမှ `/setadmin TELEGRAM_ID`, `/admin`, `/deladmin`, `/broadcast` နဲ့ `/emoji` ကို Owner အဖြစ် စီမံနိုင်ပါတယ်။ Admin တစ်ယောက်ကို `/setadmin TELEGRAM_ID` နဲ့ သတ်မှတ်နိုင်ပါတယ်။

## Start Menu Buttons

- Add Me To Your Group
- Help And Commands
- Owner — `@Pcpeam21226`
- Support — သတ်မှတ်ထားတဲ့ Support invite link
- Channel — `https://t.me/Arrlifndrnyx`

Source Code Button ကို Start Menu မှာ မထည့်ထားပါ။

## Security

`config.json`, `assistant.session`, database နဲ့ `.venv` ကို public နေရာမှာ မတင်ပါနဲ့။ Bot token၊ API hash၊ login code နဲ့ assistant session ကို လျှို့ဝှက်ထားပါ။
