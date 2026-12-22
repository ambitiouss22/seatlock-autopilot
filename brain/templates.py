"""Message templates for salon bookings, in English, Hindi and Hinglish.

The keys keep the word "seat", as the database does; people read "chair".
TODO(owner): several messages say the booking advance is adjusted against the service bill.
Confirm that this is your policy before going live.
"""
from brain.config import BUSINESS_NAME

LANGS = ("en", "hi", "hinglish")

TEMPLATES = {
    "seat_held": {
        "en": "{business}: chair {seat_no} for {slot} is held for you. Booking advance {amount}, adjusted against your service bill. You have {minutes} minutes to confirm.",
        "hi": "{business}: {slot} के लिए कुर्सी {seat_no} आपके लिए रोक दी गई है। बुकिंग एडवांस {amount}, जो आपके सर्विस बिल में एडजस्ट होगा। कन्फर्म करने के लिए {minutes} मिनट हैं।",
        "hinglish": "{business}: {slot} ke liye chair {seat_no} aapke liye hold hai. Booking advance {amount}, jo aapke service bill mein adjust hoga. Confirm karne ke liye {minutes} minute hain.",
    },
    "payment_nudge": {
        "en": "{business}: your chair is still waiting. {minutes} minutes left to pay the booking advance: {url}",
        "hi": "{business}: आपकी कुर्सी अभी रुकी हुई है। बुकिंग एडवांस भरने के लिए {minutes} मिनट बाकी हैं: {url}",
        "hinglish": "{business}: aapki chair abhi hold par hai. Booking advance pay karne ke liye {minutes} minute bache hain: {url}",
    },
    "last_call": {
        "en": "Last call: {minutes} minutes left, then your chair opens to others. Pay the advance here: {url}",
        "hi": "आखिरी मौका: {minutes} मिनट बाकी हैं, फिर कुर्सी किसी और को मिल सकती है। यहाँ एडवांस भरें: {url}",
        "hinglish": "Last call: sirf {minutes} minute bache hain, phir chair kisi aur ko mil sakti hai. Advance yahan pay karein: {url}",
    },
    "seat_released": {
        "en": "Your hold on chair {seat_no} for {slot} has ended. Reply anytime and we will check for another time.",
        "hi": "{slot} की कुर्सी {seat_no} पर आपका होल्ड खत्म हो गया है। जब चाहें जवाब दें, हम दूसरा समय देख लेंगे।",
        "hinglish": "{slot} ki chair {seat_no} ka hold khatam ho gaya hai. Jab chaho reply karo, hum doosra time check kar lenge.",
    },
    "seat_confirmed": {
        "en": "Confirmed! Chair {seat_no} for {slot} is yours. Your booking advance will be adjusted against your bill. See you at {business}.",
        "hi": "कन्फर्म! {slot} की कुर्सी {seat_no} अब आपकी है। आपका बुकिंग एडवांस बिल में एडजस्ट होगा। {business} में आपसे मिलते हैं।",
        "hinglish": "Confirmed! {slot} ki chair {seat_no} ab aapki hai. Aapka booking advance bill mein adjust hoga. {business} mein milte hain.",
    },
    "owner_approval_request": {
        "en": "Approval needed #{escalation_id}: {summary}. Reply APPROVE {escalation_id} or REJECT {escalation_id}.",
        "hi": "मंज़ूरी चाहिए #{escalation_id}: {summary}। जवाब दें APPROVE {escalation_id} या REJECT {escalation_id}।",
        "hinglish": "Approval chahiye #{escalation_id}: {summary}. Reply karein APPROVE {escalation_id} ya REJECT {escalation_id}.",
    },
    "discount_approved": {
        "en": "Good news: your booking advance is reduced by {percent}%. Please pay {amount} within {minutes} minutes: {url}",
        "hi": "अच्छी खबर: आपका बुकिंग एडवांस {percent}% कम कर दिया गया है। {minutes} मिनट में {amount} भरें: {url}",
        "hinglish": "Good news: aapka booking advance {percent}% kam ho gaya. {minutes} minute mein {amount} pay karein: {url}",
    },
    "discount_rejected": {
        "en": "Thank you for asking. We can't reduce the booking advance this time, but we would love to see you.",
        "hi": "पूछने के लिए धन्यवाद। इस बार बुकिंग एडवांस कम करना संभव नहीं है, पर आपसे मिलकर हमें खुशी होगी।",
        "hinglish": "Poochne ke liye thank you. Is baar booking advance kam karna possible nahi hai, par aap aayenge toh khushi hogi.",
    },
    "special_approved": {
        "en": "Good news: {business} can take your special request. The team will confirm the details with you.",
        "hi": "अच्छी खबर: {business} आपकी खास रिक्वेस्ट ले सकता है। टीम आपसे बाकी जानकारी कन्फर्म करेगी।",
        "hinglish": "Good news: {business} aapki special request le sakta hai. Team aapse details confirm karegi.",
    },
    "special_rejected": {
        "en": "Thank you for asking. We can't take that special request this time. We can still book a regular appointment.",
        "hi": "पूछने के लिए धन्यवाद। इस बार यह खास रिक्वेस्ट संभव नहीं है। हम आपकी सामान्य अपॉइंटमेंट बुक कर सकते हैं।",
        "hinglish": "Poochne ke liye thank you. Is baar yeh special request possible nahi hai. Regular appointment book kar sakte hain.",
    },
    "sold_out": {
        "en": "Your request was approved, but {slot} is now full. Reply and we will look at another time.",
        "hi": "आपकी रिक्वेस्ट मंज़ूर थी, पर {slot} अब भर चुका है। जवाब दें, हम दूसरा समय देखेंगे।",
        "hinglish": "Aapki request approve ho gayi thi, par {slot} ab full hai. Reply karein, hum doosra time dekhte hain.",
    },
}


def money(paise: int) -> str:
    rupees, rest = divmod(paise, 100)
    return f"₹{rupees:,}" + (f".{rest:02d}" if rest else "")


def render(template: str, lang: str, variables: dict) -> str:
    text = TEMPLATES[template][lang if lang in LANGS else "hinglish"]
    return text.format(business=BUSINESS_NAME, **variables)
