import os
import logging
import asyncio
import sqlite3
from datetime import datetime, timedelta
from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import (
    Updater, CommandHandler, MessageHandler, Filters, 
    CallbackContext, ConversationHandler, CallbackQueryHandler
)
from telethon import TelegramClient
from telethon.errors import (
    SessionPasswordNeededError, PhoneNumberInvalidError,
    PhoneCodeInvalidError, PhoneCodeExpiredError,
    SessionRevokedError, AuthKeyDuplicatedError
)
from telethon.tl.functions.account import GetAuthorizationsRequest, ResetAuthorizationRequest
from telethon.tl.functions.auth import LogOutRequest
import re
from dotenv import load_dotenv

# تحميل المتغيرات من ملف .env
load_dotenv()

# إعداد التسجيل
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# استبدال هذه القيم بمعلوماتك
API_ID = os.getenv('API_ID', '123456')
API_HASH = os.getenv('API_HASH', 'abc123')
BOT_TOKEN = os.getenv('BOT_TOKEN', 'YOUR_BOT_TOKEN')
ADMIN_USERNAME = os.getenv('ADMIN_USERNAME', '@admin_username')

# حالات المحادثة
PHONE, CODE, PASSWORD, WALLET_TYPE, WALLET_ADDRESS, WITHDRAW_AMOUNT = range(6)

# أسعار الحسابات حسب الدولة (يمكن تعديلها)
ACCOUNT_PRICES = {
    "مصر": {"سعر": "5 جنيه", "كود": "+20"},
    "السعودية": {"سعر": "10 ريال", "كود": "+966"},
    "الإمارات": {"سعر": "15 درهم", "كود": "+971"},
    "العراق": {"سعر": "5000 دينار", "كود": "+964"},
    "الجزائر": {"سعر": "100 دينار", "كود": "+213"},
    "المغرب": {"سعر": "10 درهم", "كود": "+212"},
    "سوريا": {"سعر": "1000 ليرة", "كود": "+963"},
    "اليمن": {"سعر": "500 ريال", "كود": "+967"},
    "السودان": {"سعر": "1000 جنيه", "كود": "+249"},
    "ليبيا": {"سعر": "10 دينار", "كود": "+218"},
    "الأردن": {"سعر": "2 دينار", "كود": "+962"},
    "لبنان": {"سعر": "10000 ليرة", "كود": "+961"},
    "تونس": {"سعر": "5 دينار", "كود": "+216"},
    "عمان": {"سعر": "2 ريال", "كود": "+968"},
    "الكويت": {"سعر": "1 دينار", "كود": "+965"},
    "قطر": {"سعر": "5 ريال", "كود": "+974"},
    "البحرين": {"سعر": "1 دينار", "كود": "+973"},
}

# أنواع المحافظ المتاحة
WALLET_TYPES = {
    "1": {"name": "محفظة كاش", "min_amount": 50},
    "2": {"name": "بايننس باي", "min_amount": 100},
    "3": {"name": "بيب 20", "min_amount": 75},
    "4": {"name": "تي ار اكس", "min_amount": 60}
}

# تخزين جلسات العملاء
client_sessions = {}

# إعداد قاعدة البيانات
def setup_database():
    conn = sqlite3.connect('bot_data.db')
    cursor = conn.cursor()
    
    # جدول المستخدمين
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        first_name TEXT,
        balance REAL DEFAULT 0,
        pending_balance REAL DEFAULT 0,
        referral_code TEXT UNIQUE,
        referred_by TEXT,
        join_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    ''')
    
    # جدول الحسابات المقدمة
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        phone TEXT,
        status TEXT DEFAULT 'under_review',
        review_time INTEGER DEFAULT 300,
        has_old_sessions BOOLEAN DEFAULT FALSE,
        submission_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        review_date TIMESTAMP,
        reward_amount REAL DEFAULT 0,
        rejection_reason TEXT,
        FOREIGN KEY (user_id) REFERENCES users (user_id)
    )
    ''')
    
    # جدول طلبات السحب
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS withdrawals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        wallet_type TEXT,
        wallet_address TEXT,
        amount REAL,
        status TEXT DEFAULT 'pending',
        request_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        admin_review_date TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (user_id)
    )
    ''')
    
    # جدول الإحالات
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS referrals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        referrer_id INTEGER,
        referred_id INTEGER,
        reward_amount REAL DEFAULT 0,
        date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (referrer_id) REFERENCES users (user_id),
        FOREIGN KEY (referred_id) REFERENCES users (user_id)
    )
    ''')
    
    conn.commit()
    conn.close()

setup_database()

# وظائف مساعدة للتعامل مع قاعدة البيانات
def get_user_data(user_id):
    conn = sqlite3.connect('bot_data.db')
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM users WHERE user_id = ?', (user_id,))
    user = cursor.fetchone()
    conn.close()
    return user

def update_user_balance(user_id, amount):
    conn = sqlite3.connect('bot_data.db')
    cursor = conn.cursor()
    cursor.execute('UPDATE users SET balance = balance + ? WHERE user_id = ?', (amount, user_id))
    conn.commit()
    conn.close()

def add_account_submission(user_id, phone):
    conn = sqlite3.connect('bot_data.db')
    cursor = conn.cursor()
    cursor.execute('INSERT INTO accounts (user_id, phone) VALUES (?, ?)', (user_id, phone))
    conn.commit()
    account_id = cursor.lastrowid
    conn.close()
    return account_id

def update_account_status(account_id, status, reward_amount=0, rejection_reason=None, has_old_sessions=False):
    conn = sqlite3.connect('bot_data.db')
    cursor = conn.cursor()
    
    if status == 'accepted':
        cursor.execute('''
            UPDATE accounts SET status = ?, reward_amount = ?, review_date = CURRENT_TIMESTAMP 
            WHERE id = ?
        ''', (status, reward_amount, account_id))
        
        # تحديث رصيد المستخدم
        user_id = cursor.execute('SELECT user_id FROM accounts WHERE id = ?', (account_id,)).fetchone()[0]
        update_user_balance(user_id, reward_amount)
        
    elif status == 'rejected':
        cursor.execute('''
            UPDATE accounts SET status = ?, rejection_reason = ?, review_date = CURRENT_TIMESTAMP 
            WHERE id = ?
        ''', (status, rejection_reason, account_id))
    
    elif status == 'needs_cleanup':
        cursor.execute('''
            UPDATE accounts SET status = ?, has_old_sessions = ?, review_date = CURRENT_TIMESTAMP 
            WHERE id = ?
        ''', (status, has_old_sessions, account_id))
    
    conn.commit()
    conn.close()

def get_user_accounts_stats(user_id):
    conn = sqlite3.connect('bot_data.db')
    cursor = conn.cursor()
    
    cursor.execute('SELECT COUNT(*) FROM accounts WHERE user_id = ? AND status = "accepted"', (user_id,))
    accepted = cursor.fetchone()[0]
    
    cursor.execute('SELECT COUNT(*) FROM accounts WHERE user_id = ? AND status = "rejected"', (user_id,))
    rejected = cursor.fetchone()[0]
    
    cursor.execute('SELECT COUNT(*) FROM accounts WHERE user_id = ? AND status IN ("under_review", "needs_cleanup")', (user_id,))
    pending = cursor.fetchone()[0]
    
    cursor.execute('SELECT SUM(reward_amount) FROM accounts WHERE user_id = ? AND status = "accepted"', (user_id,))
    total_rewards = cursor.fetchone()[0] or 0
    
    cursor.execute('SELECT SUM(reward_amount) FROM accounts WHERE user_id = ? AND status IN ("under_review", "needs_cleanup")', (user_id,))
    pending_rewards = cursor.fetchone()[0] or 0
    
    conn.close()
    
    return accepted, rejected, pending, total_rewards, pending_rewards

def create_withdrawal_request(user_id, wallet_type, wallet_address, amount):
    conn = sqlite3.connect('bot_data.db')
    cursor = conn.cursor()
    
    cursor.execute('''
        INSERT INTO withdrawals (user_id, wallet_type, wallet_address, amount)
        VALUES (?, ?, ?, ?)
    ''', (user_id, wallet_type, wallet_address, amount))
    
    conn.commit()
    withdrawal_id = cursor.lastrowid
    conn.close()
    
    return withdrawal_id

def get_user_balance(user_id):
    conn = sqlite3.connect('bot_data.db')
    cursor = conn.cursor()
    cursor.execute('SELECT balance FROM users WHERE user_id = ?', (user_id,))
    balance = cursor.fetchone()[0] or 0
    conn.close()
    return balance

def update_user_data(user_id, username, first_name):
    conn = sqlite3.connect('bot_data.db')
    cursor = conn.cursor()
    
    cursor.execute('SELECT COUNT(*) FROM users WHERE user_id = ?', (user_id,))
    exists = cursor.fetchone()[0]
    
    if exists:
        cursor.execute('UPDATE users SET username = ?, first_name = ? WHERE user_id = ?', 
                      (username, first_name, user_id))
    else:
        # إنشاء رمز دعوة فريد
        referral_code = f"ref{user_id}{datetime.now().strftime('%H%M%S')}"
        cursor.execute('''
            INSERT INTO users (user_id, username, first_name, referral_code)
            VALUES (?, ?, ?, ?)
        ''', (user_id, username, first_name, referral_code))
    
    conn.commit()
    conn.close()

# وظائف البوت الرئيسية
def start(update: Update, context: CallbackContext) -> None:
    user = update.message.from_user
    user_id = user.id
    username = user.username
    first_name = user.first_name
    
    # تحديث بيانات المستخدم في قاعدة البيانات
    update_user_data(user_id, username, first_name)
    
    # عرض القائمة الرئيسية
    show_main_menu(update, context)

def show_main_menu(update: Update, context: CallbackContext) -> None:
    keyboard = [
        ['بيع حساب جديد'],
        ['حسابي'],
        ['سحب الرصيد'],
        ['أسعار الحسابات'],
        ['دعوة الأصدقاء'],
        ['التواصل مع الدعم']
    ]
    
    reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
    
    update.message.reply_text(
        "مرحباً بك في بوت بيع حسابات التليجرام! 👋\n\n"
        "اختر من القائمة أدناه:", 
        reply_markup=reply_markup
    )

def handle_menu_selection(update: Update, context: CallbackContext) -> None:
    text = update.message.text
    
    if text == 'بيع حساب جديد':
        sell_new_account(update, context)
    elif text == 'حسابي':
        show_my_account(update, context)
    elif text == 'سحب الرصيد':
        start_withdrawal(update, context)
    elif text == 'أسعار الحسابات':
        show_account_prices(update, context)
    elif text == 'دعوة الأصدقاء':
        show_referral_info(update, context)
    elif text == 'التواصل مع الدعم':
        contact_support(update, context)

def sell_new_account(update: Update, context: CallbackContext) -> int:
    update.message.reply_text(
        "لبيع حساب تليجرام، يرجى إرسال رقم الهاتف بالتنسيق الدولي (مثال: +20123456789)",
        reply_markup=ReplyKeyboardMarkup([['إلغاء']], resize_keyboard=True, one_time_keyboard=True)
    )
    return PHONE

def handle_phone(update: Update, context: CallbackContext) -> int:
    user_id = update.message.from_user.id
    phone = update.message.text
    
    if phone == 'إلغاء':
        return cancel_operation(update, context)
    
    # التحقق من صحة رقم الهاتف
    if not re.match(r'^\+[1-9]\d{1,14}$', phone):
        update.message.reply_text(
            "❌ رقم الهاتف غير صحيح. يرجى إرسال رقم هاتف صحيح بالتنسيق الدولي (مثال: +20123456789)"
        )
        return PHONE
    
    # حفظ رقم الهاتف
    context.user_data['phone'] = phone
    
    # إرسال كود التحقق
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    success, error = loop.run_until_complete(send_verification_code(phone))
    loop.close()
    
    if not success:
        update.message.reply_text(f"❌ {error}")
        return ConversationHandler.END
    
    update.message.reply_text(
        "تم إرسال كود التحقق إلى حسابك على تليجرام. 📲\n\n"
        "يرجى إرسال الكود الآن (5 أرقام):",
        reply_markup=ReplyKeyboardMarkup([['إلغاء']], resize_keyboard=True, one_time_keyboard=True)
    )
    
    return CODE

async def send_verification_code(phone):
    """إرسال كود التحقق إلى الرقم"""
    try:
        client = TelegramClient(f"sessions/{phone}", API_ID, API_HASH)
        await client.connect()
        
        sent = await client.send_code_request(phone)
        client_sessions[phone] = {
            'client': client,
            'phone_code_hash': sent.phone_code_hash
        }
        
        return True, None
    except PhoneNumberInvalidError:
        return False, "رقم الهاتف غير صحيح"
    except Exception as e:
        return False, f"خطأ في إرسال الكود: {str(e)}"

def handle_code(update: Update, context: CallbackContext) -> int:
    user_id = update.message.from_user.id
    code = update.message.text
    phone = context.user_data.get('phone')
    
    if not phone:
        update.message.reply_text("❌ حدث خطأ. يرجى البدء من جديد باستخدام /start")
        return ConversationHandler.END
    
    if code == 'إلغاء':
        return cancel_operation(update, context)
    
    # التحقق من صحة الكود
    if not re.match(r'^\d{5}$', code):
        update.message.reply_text("❌ كود التحقق يجب أن يكون 5 أرقام. يرجى المحاولة مرة أخرى:")
        return CODE
    
    # تسجيل الدخول بالكود
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    success, needs_password, error = loop.run_until_complete(sign_in_with_code(phone, code))
    loop.close()
    
    if success:
        # بدء عملية فحص الحساب
        return handle_successful_login(update, context, phone)
    elif needs_password:
        context.user_data['needs_password'] = True
        update.message.reply_text("🔒 الحساب محمي بكلمة مرور ثنائية. يرجى إرسال كلمة المرور الآن:")
        return PASSWORD
    else:
        update.message.reply_text(f"❌ {error}\n\nيرجى المحاولة مرة أخرى باستخدام /start")
        return ConversationHandler.END

async def sign_in_with_code(phone, code):
    """تسجيل الدخول باستخدام كود التحقق"""
    try:
        if phone not in client_sessions:
            return False, False, "لم يتم إرسال كود التحقق لهذا الرقم"
        
        client = client_sessions[phone]['client']
        phone_code_hash = client_sessions[phone]['phone_code_hash']
        
        await client.sign_in(phone, code, phone_code_hash=phone_code_hash)
        return True, False, None
    except SessionPasswordNeededError:
        return False, True, "الحساب محمي بكلمة مرور ثنائية"
    except PhoneCodeInvalidError:
        return False, False, "كود التحقق غير صحيح"
    except PhoneCodeExpiredError:
        return False, False, "كود التحقق منتهي الصلاحية"
    except Exception as e:
        return False, False, f"خطأ في التسجيل: {str(e)}"

def handle_password(update: Update, context: CallbackContext) -> int:
    user_id = update.message.from_user.id
    password = update.message.text
    phone = context.user_data.get('phone')
    
    if not phone:
        update.message.reply_text("❌ حدث خطأ. يرجى البدء من جديد باستخدام /start")
        return ConversationHandler.END
    
    # تسجيل الدخول بكلمة المرور
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    success, error = loop.run_until_complete(sign_in_with_password(phone, password))
    loop.close()
    
    if success:
        return handle_successful_login(update, context, phone)
    else:
        update.message.reply_text(f"❌ {error}\n\nيرجى المحاولة مرة أخرى باستخدام /start")
        return ConversationHandler.END

async def sign_in_with_password(phone, password):
    """تسجيل الدخول باستخدام كلمة المرور"""
    try:
        if phone not in client_sessions:
            return False, "لم يتم إرسال كود التحقق لهذا الرقم"
        
        client = client_sessions[phone]['client']
        await client.sign_in(password=password)
        return True, None
    except Exception as e:
        return False, f"كلمة المرور غير صحيحة: {str(e)}"

def handle_successful_login(update: Update, context: CallbackContext, phone: str) -> int:
    user_id = update.message.from_user.id
    
    # إضافة الحساب إلى قاعدة البيانات
    account_id = add_account_submission(user_id, phone)
    
    # بدء عملية فحص الحساب (سيتم تنفيذها في الخلفية)
    context.job_queue.run_once(
        check_account_quality, 
        2,  # بدء الفحص بعد ثانيتين
        context={'user_id': user_id, 'account_id': account_id, 'phone': phone, 'update': update}
    )
    
    update.message.reply_text(
        "✅ تم تسجيل الدخول بنجاح!\n\n"
        "حسابك قيد المراجعة الآن. ستستغرق عملية المراجعة حوالي 5 دقائق.\n"
        "سيتم إعلامك بنتيجة المراجعة قريباً.",
        reply_markup=ReplyKeyboardMarkup([['الرئيسية']], resize_keyboard=True)
    )
    
    return ConversationHandler.END

def check_account_quality(context: CallbackContext):
    """فحص جودة الحساب (تتم في الخلفية)"""
    job_context = context.job.context
    user_id = job_context['user_id']
    account_id = job_context['account_id']
    phone = job_context['phone']
    update = job_context['update']
    
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    
    try:
        # فحص الجلسات النشطة
        has_old_sessions = loop.run_until_complete(check_active_sessions(phone))
        
        if has_old_sessions:
            # يوجد جلسات قديمة، يحتاج إلى تنظيف بعد 24 ساعة
            update_account_status(account_id, 'needs_cleanup', has_old_sessions=True)
            
            # إرسال رسالة للمستخدم
            context.bot.send_message(
                chat_id=user_id,
                text=f"⚠️ تم اكتشاف جلسات قديمة على حسابك {phone}.\n\n"
                     "سيتم إعادة المحاولة بعد 24 ساعة لمحاولة الخروج من هذه الجلسات.\n"
                     "إذا لم تتمكن من الخروج من الجلسات بنفسك، يمكنك التواصل مع الدعم للمساعدة."
            )
            
            # جدولة إعادة المحاولة بعد 24 ساعة
            context.job_queue.run_once(
                retry_account_check, 
                24 * 60 * 60,  # بعد 24 ساعة
                context={'user_id': user_id, 'account_id': account_id, 'phone': phone}
            )
            
        else:
            # فحص حالة الحساب
            is_valid, rejection_reason = loop.run_until_complete(check_account_validity(phone))
            
            if is_valid:
                # حساب سليم - منح المكافأة
                reward = calculate_reward(phone)  # حساب المكافأة حسب الدولة
                update_account_status(account_id, 'accepted', reward_amount=reward)
                
                # إرسال رسالة القبول
                context.bot.send_message(
                    chat_id=user_id,
                    text=f"✅ تم قبول حسابك {phone}!\n\n"
                         f"تم إضافة {reward} جنيه إلى رصيدك.\n"
                         f"شكراً لمساهمتك في منصتنا! 🎉"
                )
                
            else:
                # حساب مرفوض
                update_account_status(account_id, 'rejected', rejection_reason=rejection_reason)
                
                # إرسال رسالة الرفض
                context.bot.send_message(
                    chat_id=user_id,
                    text=f"❌ لم يتم قبول حسابك {phone}.\n\n"
                         f"السبب: {rejection_reason}\n\n"
                         "يمكنك المحاولة بحساب آخر أو التواصل مع الدعم للمساعدة."
                )
                
    except Exception as e:
        logger.error(f"Error checking account quality: {e}")
        
        # في حالة الخطأ، نعتبر الحساب مرفوضاً
        update_account_status(account_id, 'rejected', rejection_reason="خطأ في فحص الجودة")
        
        context.bot.send_message(
            chat_id=user_id,
            text=f"❌ حدث خطأ أثناء فحص حسابك {phone}.\n\n"
                 "يرجى المحاولة لاحقاً أو التواصل مع الدعم."
        )
    
    finally:
        loop.close()
        # تنظيف الجلسة
        if phone in client_sessions:
            try:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                loop.run_until_complete(client_sessions[phone]['client'].disconnect())
                loop.close()
            except:
                pass
            finally:
                del client_sessions[phone]

async def check_active_sessions(phone):
    """فحص الجلسات النشطة على الحساب"""
    try:
        if phone not in client_sessions:
            return True
        
        client = client_sessions[phone]['client']
        authorizations = await client(GetAuthorizationsRequest())
        
        # نعتبر أن هناك جلسات قديمة إذا كان هناك أكثر من جلسة واحدة (الجلسة الحالية)
        return len(authorizations.authorizations) > 1
        
    except Exception as e:
        logger.error(f"Error checking active sessions: {e}")
        return True  # في حالة الخطأ، نفترض وجود جلسات قديمة

async def check_account_validity(phone):
    """فحص إذا كان الحساب سليماً (غير محظور/معلق/محذوف)"""
    try:
        if phone not in client_sessions:
            return False, "فشل في الاتصال بالحساب"
        
        client = client_sessions[phone]['client']
        
        # محاولة الحصول على معلومات الحساب
        me = await client.get_me()
        
        if not me:
            return False, "الحساب غير موجود"
        
        # يمكن إضافة المزيد من الفحوصات هنا
        # مثل التحقق من حالة الحساب، آخر نشاط، إلخ.
        
        return True, None
        
    except Exception as e:
        logger.error(f"Error checking account validity: {e}")
        return False, "حساب غير صالح أو معطل"

def calculate_reward(phone):
    """حساب المكافأة بناءً على دولة الرقم"""
    # هذا مثال بسيط - يمكن تطويره ليتحقق من دولة الرقم فعلياً
    # حالياً نعيد مكافأة ثابتة
    return 10.0

async def retry_account_check(phone):
    """إعادة فحص الحساب بعد 24 ساعة لمحاولة تنظيف الجلسات"""
    try:
        if phone not in client_sessions:
            return False, "فشل في الاتصال بالحساب"
        
        client = client_sessions[phone]['client']
        
        # محاولة الخروج من جميع الجلسات النشطة
        authorizations = await client(GetAuthorizationsRequest())
        for auth in authorizations.authorizations:
            if not auth.current:
                try:
                    await client(ResetAuthorizationRequest(hash=auth.hash))
                except:
                    pass
        
        # إعادة فحص الجلسات
        authorizations = await client(GetAuthorizationsRequest())
        has_old_sessions = len(authorizations.authorizations) > 1
        
        return not has_old_sessions, None
        
    except Exception as e:
        logger.error(f"Error in retry account check: {e}")
        return False, str(e)

def retry_account_check(context: CallbackContext):
    """إعادة فحص الحساب بعد 24 ساعة"""
    job_context = context.job.context
    user_id = job_context['user_id']
    account_id = job_context['account_id']
    phone = job_context['phone']
    
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    
    try:
        # محاولة تنظيف الجلسات
        success, error = loop.run_until_complete(retry_account_check(phone))
        
        if success:
            # إعادة فحص الحساب
            is_valid, rejection_reason = loop.run_until_complete(check_account_validity(phone))
            
            if is_valid:
                # حساب سليم الآن - منح المكافأة
                reward = calculate_reward(phone)
                update_account_status(account_id, 'accepted', reward_amount=reward)
                
                # إرسال رسالة القبول
                context.bot.send_message(
                    chat_id=user_id,
                    text=f"✅ تم قبول حسابك {phone} بعد التنظيف!\n\n"
                         f"تم إضافة {reward} جنيه إلى رصيدك.\n"
                         f"شكراً لصبرك ومساهمتك في منصتنا! 🎉"
                )
                
            else:
                # لا يزال الحساب مرفوضاً
                update_account_status(account_id, 'rejected', rejection_reason=rejection_reason)
                
                # إرسال رسالة الرفض
                context.bot.send_message(
                    chat_id=user_id,
                    text=f"❌ لم يتم قبول حسابك {phone} حتى بعد فترة الانتظار.\n\n"
                         f"السبب: {rejection_reason}\n\n"
                         "يمكنك المحاولة بحساب آخر أو التواصل مع الدعم للمساعدة."
                )
                
        else:
            # فشل التنظيف
            update_account_status(account_id, 'rejected', rejection_reason="فشل في تنظيف الجلسات النشطة")
            
            # إرسال رسالة الرفض
            context.bot.send_message(
                chat_id=user_id,
                text=f"❌ لم نتمكن من تنظيف الجلسات النشطة على حسابك {phone}.\n\n"
                     "يمكنك المحاولة بحساب آخر أو التواصل مع الدعم للمساعدة."
            )
            
    except Exception as e:
        logger.error(f"Error in retry account check: {e}")
        
        # في حالة الخطأ، نرفض الحساب
        update_account_status(account_id, 'rejected', rejection_reason="خطأ في إعادة الفحص")
        
        context.bot.send_message(
            chat_id=user_id,
            text=f"❌ حدث خطأ أثناء إعادة فحص حسابك {phone}.\n\n"
                 "يرجى المحاولة بحساب آخر أو التواصل مع الدعم."
        )
    
    finally:
        loop.close()
        # تنظيف الجلسة
        if phone in client_sessions:
            try:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                loop.run_until_complete(client_sessions[phone]['client'].disconnect())
                loop.close()
            except:
                pass
            finally:
                del client_sessions[phone]

def show_my_account(update: Update, context: CallbackContext) -> None:
    user_id = update.message.from_user.id
    user = get_user_data(user_id)
    
    if not user:
        update.message.reply_text("❌ لم يتم العثور على بياناتك. يرجى استخدام /start أولاً.")
        return
    
    # الحصول على إحصائيات الحسابات
    accepted, rejected, pending, total_rewards, pending_rewards = get_user_accounts_stats(user_id)
    balance = get_user_balance(user_id)
    
    message = (
        f"👤 **حسابك الشخصي**\n\n"
        f"**الاسم:** {user[2] or 'غير معروف'}\n"
        f"**اليوزر:** @{user[1] or 'غير معروف'}\n"
        f"**رقمك:** {user[0]}\n\n"
        f"**الحسابات المقبولة:** {accepted}\n"
        f"**الحسابات المرفوضة:** {rejected}\n"
        f"**الحسابات قيد المراجعة:** {pending}\n\n"
        f"**رصيدك الحالي:** {balance:.2f} جنيه\n"
        f"**الرصيد المحتمل:** {pending_rewards:.2f} جنيه\n\n"
        f"**إجمالي أرباحك:** {total_rewards:.2f} جنيه"
    )
    
    update.message.reply_text(message, parse_mode='Markdown')

def start_withdrawal(update: Update, context: CallbackContext) -> int:
    user_id = update.message.from_user.id
    balance = get_user_balance(user_id)
    
    if balance <= 0:
        update.message.reply_text("❌ رصيدك الحالي صفر. لا يمكنك سحب أي مبلغ.")
        return ConversationHandler.END
    
    # عرض خيارات المحافظ
    keyboard = [
        [InlineKeyboardButton("محفظة كاش", callback_data='withdraw_1')],
        [InlineKeyboardButton("بايننس باي", callback_data='withdraw_2')],
        [InlineKeyboardButton("بيب 20", callback_data='withdraw_3')],
        [InlineKeyboardButton("تي ار اكس", callback_data='withdraw_4')],
        [InlineKeyboardButton("إلغاء", callback_data='withdraw_cancel')]
    ]
    
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    update.message.reply_text(
        f"💳 **طلب سحب الرصيد**\n\n"
        f"رصيدك الحالي: {balance:.2f} جنيه\n\n"
        "اختر نوع المحفظة التي تريد السحب إليها:",
        reply_markup=reply_markup,
        parse_mode='Markdown'
    )
    
    return WALLET_TYPE

def handle_wallet_type(update: Update, context: CallbackContext) -> int:
    query = update.callback_query
    query.answer()
    
    user_id = query.from_user.id
    data = query.data
    
    if data == 'withdraw_cancel':
        query.edit_message_text("❌ تم إلغاء عملية السحب.")
        return ConversationHandler.END
    
    wallet_type_id = data.replace('withdraw_', '')
    
    if wallet_type_id not in WALLET_TYPES:
        query.edit_message_text("❌ نوع المحفظة غير صحيح.")
        return ConversationHandler.END
    
    wallet_type = WALLET_TYPES[wallet_type_id]['name']
    min_amount = WALLET_TYPES[wallet_type_id]['min_amount']
    
    context.user_data['wallet_type'] = wallet_type
    context.user_data['wallet_type_id'] = wallet_type_id
    context.user_data['min_amount'] = min_amount
    
    query.edit_message_text(
        f"💳 **طلب سحب إلى {wallet_type}**\n\n"
        f"الحد الأدنى للسحب: {min_amount} جنيه\n\n"
        "أرسل عنوان المحفظة أو رقم المحفظة:",
        parse_mode='Markdown'
    )
    
    return WALLET_ADDRESS

def handle_wallet_address(update: Update, context: CallbackContext) -> int:
    user_id = update.message.from_user.id
    wallet_address = update.message.text
    wallet_type = context.user_data.get('wallet_type')
    min_amount = context.user_data.get('min_amount')
    balance = get_user_balance(user_id)
    
    context.user_data['wallet_address'] = wallet_address
    
    if balance < min_amount:
        update.message.reply_text(
            f"❌ رصيدك الحالي {balance:.2f} جنيه أقل من الحد الأدنى للسحب ({min_amount} جنيه)."
        )
        return ConversationHandler.END
    
    keyboard = [
        [InlineKeyboardButton(f"سحب كامل الرصيد ({balance:.2f} جنيه)", callback_data='withdraw_full')],
        [InlineKeyboardButton("تحديد مبلغ آخر", callback_data='withdraw_custom')],
        [InlineKeyboardButton("إلغاء", callback_data='withdraw_cancel')]
    ]
    
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    update.message.reply_text(
        f"💳 **طلب سحب إلى {wallet_type}**\n\n"
        f"العنوان: {wallet_address}\n"
        f"رصيدك الحالي: {balance:.2f} جنيه\n"
        f"الحد الأدنى: {min_amount} جنيه\n\n"
        "اختر مبلغ السحب:",
        reply_markup=reply_markup,
        parse_mode='Markdown'
    )
    
    return WITHDRAW_AMOUNT

def handle_withdraw_amount(update: Update, context: CallbackContext) -> int:
    query = update.callback_query
    query.answer()
    
    user_id = query.from_user.id
    data = query.data
    balance = get_user_balance(user_id)
    wallet_type = context.user_data.get('wallet_type')
    wallet_address = context.user_data.get('wallet_address')
    min_amount = context.user_data.get('min_amount')
    
    if data == 'withdraw_cancel':
        query.edit_message_text("❌ تم إلغاء عملية السحب.")
        return ConversationHandler.END
    
    if data == 'withdraw_full':
        amount = balance
    else:  # withdraw_custom
        query.edit_message_text(
            f"أرسل مبلغ السحب (بين {min_amount} و {balance:.2f} جنيه):"
        )
        context.user_data['awaiting_custom_amount'] = True
        return WITHDRAW_AMOUNT
    
    # التحقق من صحة المبلغ
    if amount < min_amount:
        query.edit_message_text(
            f"❌ المبلغ {amount:.2f} جنيه أقل من الحد الأدنى للسحب ({min_amount} جنيه)."
        )
        return ConversationHandler.END
    
    if amount > balance:
        query.edit_message_text(
            f"❌ المبلغ {amount:.2f} جنيه أكبر من رصيدك الحالي ({balance:.2f} جنيه)."
        )
        return ConversationHandler.END
    
    # إنشاء طلب السحب
    withdrawal_id = create_withdrawal_request(user_id, wallet_type, wallet_address, amount)
    
    query.edit_message_text(
        f"✅ تم تقديم طلب السحب بنجاح!\n\n"
        f"**رقم الطلب:** #{withdrawal_id}\n"
        f"**المبلغ:** {amount:.2f} جنيه\n"
        f"**المحفظة:** {wallet_type}\n"
        f"**العنوان:** {wallet_address}\n\n"
        "سيتم مراجعة طلبك من قبل الإدارة خلال 24 ساعة.\n"
        "سيتم إعلامك بنتيجة المراجعة.",
        parse_mode='Markdown'
    )
    
    # إرسال إشعار للمشرف
    try:
        user = get_user_data(user_id)
        admin_message = (
            f"📋 **طلب سحب جديد**\n\n"
            f"**رقم الطلب:** #{withdrawal_id}\n"
            f"**المستخدم:** {user[2]} (@{user[1]})\n"
            f"**المبلغ:** {amount:.2f} جنيه\n"
            f"**المحفظة:** {wallet_type}\n"
            f"**العنوان:** {wallet_address}"
        )
        
        context.bot.send_message(ADMIN_USERNAME, admin_message, parse_mode='Markdown')
    except Exception as e:
        logger.error(f"Failed to send admin notification: {e}")
    
    return ConversationHandler.END

def handle_custom_amount(update: Update, context: CallbackContext) -> int:
    user_id = update.message.from_user.id
    amount_text = update.message.text
    balance = get_user_balance(user_id)
    min_amount = context.user_data.get('min_amount')
    
    try:
        amount = float(amount_text)
    except ValueError:
        update.message.reply_text("❌ يرجى إدخال مبلغ صحيح.")
        return WITHDRAW_AMOUNT
    
    # التحقق من صحة المبلغ
    if amount < min_amount:
        update.message.reply_text(
            f"❌ المبلغ {amount:.2f} جنيه أقل من الحد الأدنى للسحب ({min_amount} جنيه)."
        )
        return ConversationHandler.END
    
    if amount > balance:
        update.message.reply_text(
            f"❌ المبلغ {amount:.2f} جنيه أكبر من رصيدك الحالي ({balance:.2f} جنيه)."
        )
        return ConversationHandler.END
    
    wallet_type = context.user_data.get('wallet_type')
    wallet_address = context.user_data.get('wallet_address')
    
    # إنشاء طلب السحب
    withdrawal_id = create_withdrawal_request(user_id, wallet_type, wallet_address, amount)
    
    update.message.reply_text(
        f"✅ تم تقديم طلب السحب بنجاح!\n\n"
        f"**رقم الطلب:** #{withdrawal_id}\n"
        f"**المبلغ:** {amount:.2f} جنيه\n"
        f"**المحفظة:** {wallet_type}\n"
        f"**العنوان:** {wallet_address}\n\n"
        "سيتم مراجعة طلبك من قبل الإدارة خلال 24 ساعة.\n"
        "سيتم إعلامك بنتيجة المراجعة.",
        parse_mode='Markdown'
    )
    
    # إرسال إشعار للمشرف
    try:
        user = get_user_data(user_id)
        admin_message = (
            f"📋 **طلب سحب جديد**\n\n"
            f"**رقم الطلب:** #{withdrawal_id}\n"
            f"**المستخدم:** {user[2]} (@{user[1]})\n"
            f"**المبلغ:** {amount:.2f} جنيه\n"
            f"**المحفظة:** {wallet_type}\n"
            f"**العنوان:** {wallet_address}"
        )
        
        context.bot.send_message(ADMIN_USERNAME, admin_message, parse_mode='Markdown')
    except Exception as e:
        logger.error(f"Failed to send admin notification: {e}")
    
    return ConversationHandler.END

def show_account_prices(update: Update, context: CallbackContext) -> None:
    message = "💰 **أسعار الحسابات حسب الدولة**\n\n"
    
    for country, info in ACCOUNT_PRICES.items():
        message += f"**{country}** ({info['كود']}) - {info['سعر']}\n"
    
    message += "\nلبيع حساب، اختر 'بيع حساب جديد' من القائمة الرئيسية."
    
    update.message.reply_text(message, parse_mode='Markdown')

def show_referral_info(update: Update, context: CallbackContext) -> None:
    user_id = update.message.from_user.id
    user = get_user_data(user_id)
    
    if not user or not user[5]:  # referral_code
        update.message.reply_text("❌ لم يتم العثور على رمز الدعوة الخاص بك.")
        return
    
    referral_code = user[5]
    referral_link = f"https://t.me/{context.bot.username}?start={referral_code}"
    
    message = (
        "👥 **دعوة الأصدقاء**\n\n"
        "ادع أصدقاءك لكسب 1٪ من أرباحهم!\n\n"
        f"**رابط الدعوة:** {referral_link}\n"
        f"**كود الدعوة:** {referral_code}\n\n"
        "عندما يسجل صديقك باستخدام رابط الدعوة الخاص بك، ستحصل على 1٪ من أرباحه."
    )
    
    update.message.reply_text(message, parse_mode='Markdown')

def contact_support(update: Update, context: CallbackContext) -> None:
    message = (
        "📞 **التواصل مع الدعم**\n\n"
        "للاستفسار أو المساعدة، يمكنك التواصل مع الدعم:\n\n"
        f"المشرف: {ADMIN_USERNAME}\n\n"
        "سنكون سعداء بمساعدتك في أي وقت! 🤝"
    )
    
    update.message.reply_text(message, parse_mode='Markdown')

def cancel_operation(update: Update, context: CallbackContext) -> int:
    update.message.reply_text(
        "تم إلغاء العملية.",
        reply_markup=ReplyKeyboardMarkup([['الرئيسية']], resize_keyboard=True)
    )
    return ConversationHandler.END

def handle_main_menu(update: Update, context: CallbackContext) -> None:
    text = update.message.text
    
    if text == 'الرئيسية':
        show_main_menu(update, context)

def main() -> None:
    # إنشاء Updater
    updater = Updater(BOT_TOKEN)
    dp = updater.dispatcher

    # إعداد معالج المحادثة لبيع الحسابات
    conv_handler = ConversationHandler(
        entry_points=[MessageHandler(Filters.regex('^بيع حساب جديد$'), sell_new_account)],
        states={
            PHONE: [MessageHandler(Filters.text & ~Filters.command, handle_phone)],
            CODE: [MessageHandler(Filters.text & ~Filters.command, handle_code)],
            PASSWORD: [MessageHandler(Filters.text & ~Filters.command, handle_password)],
        },
        fallbacks=[
            CommandHandler('cancel', cancel_operation),
            MessageHandler(Filters.regex('^إلغاء$'), cancel_operation)
        ],
    )

    # إعداد معالج المحادثة لسحب الرصيد
    withdraw_conv = ConversationHandler(
        entry_points=[MessageHandler(Filters.regex('^سحب الرصيد$'), start_withdrawal)],
        states={
            WALLET_TYPE: [CallbackQueryHandler(handle_wallet_type)],
            WALLET_ADDRESS: [MessageHandler(Filters.text & ~Filters.command, handle_wallet_address)],
            WITHDRAW_AMOUNT: [
                CallbackQueryHandler(handle_withdraw_amount),
                MessageHandler(Filters.text & ~Filters.command, handle_custom_amount)
            ],
        },
        fallbacks=[
            CommandHandler('cancel', cancel_operation),
            MessageHandler(Filters.regex('^إلغاء$'), cancel_operation),
            CallbackQueryHandler(cancel_operation, pattern='^withdraw_cancel$')
        ],
    )

    # إضافة المعالجات
    dp.add_handler(CommandHandler("start", start))
    dp.add_handler(conv_handler)
    dp.add_handler(withdraw_conv)
    dp.add_handler(MessageHandler(Filters.text & ~Filters.command, handle_menu_selection))
    dp.add_handler(MessageHandler(Filters.regex('^الرئيسية$'), handle_main_menu))

    # بدء البوت
    updater.start_polling()
    logger.info("Bot started successfully!")
    updater.idle()

if __name__ == '__main__':
    main()