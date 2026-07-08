# AI Event Recap App — MVP Design Document (Rev. 2)

**Status:** MVP Plan (Strengthened)  
**Working title:** `AfterStory`  
**Core positioning:** “Drop the photos. Get the recap.”

## Summary
The MVP is a native iOS app that lets a host create a birthday/party event, invite friends via link or QR, collect photos and short notes, then generate a shareable AI recap pack. The differentiator is turning those photos and notes into highly shareable social content, rather than just acting as a shared folder.

## Key Updates from Rev. 1 (Based on Critiques)
1. **Narrowed MVP Scope for Speed:** Reduced to 1 core theme and 6 cards to ensure high quality and a realistic 6-8 week timeline. Newspaper feature deferred to V2.
2. **Asynchronous AI Generation:** Added background jobs + push notifications since analyzing 50+ photos takes time.
3. **Strict Free Tier Limits:** Added strict rate limiting to prevent abuse (e.g., 1 recap generation per free event).
4. **Clear Auth Strategy:** "Sign in with Apple" for the Host app.
5. **Guest Upload UX Defined:** Web-based, mobile-first, multi-photo select, no-auth but rate-limited to prevent spam.

---

## Product Scope

### Solution
A host creates an event, guests contribute photos and optional notes via a web link, and AI generates a polished recap pack:
- “Gecenin MVP’si” (MVP of the Night)
- “En beklenmedik an” (Most Unexpected Moment)
- “En iyi story malzemesi” (Best Story Material)
- “Gecenin ana karakteri” (Main Character)
- 6 Instagram/WhatsApp shareable cards.

## MVP User Flow
1. **Host Login:** Sign in with Apple.
2. **Create Event:** Host creates event (vibe selector: funny, sweet, chaotic).
3. **Invite Guests:** App generates QR/link.
4. **Guest Upload (Web):** Guests open the link in their browser, select multiple photos, add optional notes, and upload. No app install required.
5. **Review:** Host reviews media inside the iOS app and taps "Generate Recap".
6. **Processing (Async):** User can leave the app. A push notification arrives when the AI Recap is ready (estimated 30-90 seconds).
7. **Preview & Export:** 
   - Free: 3 watermarked cards.
   - Paid Event Pack: Unlocks full recap (6 cards), no watermark, high-res export.

## Monetization
**Free Tier:**
- 1 active event.
- Up to 20 uploaded photos.
- 1 AI generation attempt (to control OpenAI API costs).
- 3 generated cards with watermark.

**Paid Event Pack ($4.99 - $9.99 via StoreKit 2):**
- Up to 150 photos.
- 6-10 recap cards without watermark.
- Unlimited generations/edits.

## System Architecture
- **Mobile:** Native iOS (SwiftUI, PhotosPicker, ShareLink, StoreKit 2).
- **Backend:** Python + FastAPI (hosted on Render/Fly.io).
- **Database & Storage:** PostgreSQL + Cloudflare R2 (cheap egress).
- **Jobs:** Celery/RQ + Redis for async AI processing.
- **AI:** GPT-4o or Claude 3.5 Sonnet for vision + structured JSON output.
- **Auth:** Sign in with Apple (iOS) + JWT.

## AI Pipeline Detail
1. **Media Filtering:** Downscale images heavily (e.g., max 1024px) before sending to AI to save costs and reduce latency.
2. **Scene Understanding:** Generate short captions and mood per image.
3. **Structured Generation:** Output a strict JSON structure containing the awards and card copy.
4. **Card Rendering:** Handled purely on the iOS client via SwiftUI `ImageRenderer` (Zero AI image generation to keep costs low and output predictable).
