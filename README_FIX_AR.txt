إصلاح انهيار البوت
==================
الخطأ: NameError: name 'ChatJoinRequestHandler' is not defined

الملفات (استبدلها بنفس المسارات داخل المشروع):
1) bot_app/shared.py        -> إضافة استيراد ChatJoinRequestHandler
2) bot_app/join_rewards.py  -> ملف جديد (كان ناقصاً داخل bot_app) ويحتوي handle_channel_join_request
                               وكذلك channel_is_request و get_join_reward_jewels المستخدمة في الأزرار.

بعد الاستبدال أعد نشر/تشغيل البوت.
