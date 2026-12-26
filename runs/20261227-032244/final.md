# CampusSync: Intelligent Group Study Matcher
> Ekta smart campus web app ja simulated real-time tracking ar heuristic rules diye student der empty study space khuje pete ebong collaboration make korte sahajjo kore.

**Shesh score (notun bicharok):** 77.8/100  ·  **Moderator er score (best round):** 82.5/100  ·  **Notun bicharoker raay:** accept

## Problem (Somossa)
Campus e student ra onek somoy study room ba group discussion space khuje ber korte time waste kore, ja tader assignment deadline ba exam er stress baray. Amra dhore nichhi je ekta choto survey ba quick interview e student ra protidin 15-20 minute room khuje ber korte giye thake, kintu ei data officially verify kora hoyni.

## Solution (Samadhan)
Ekta web-based platform (React frontend + FastAPI backend) je campus er class schedule, user preference (group size, preferred time slot) ar static room timetable ke combine kore smart suggestion dey. System ta real-time sensor data na use kore, baro heuristic algorithm (time-slot matching + occupancy pattern) diye next 2 ghonta er availability predict kore, ebong admin panel theke manual status update kora jay. Demo te mock data use kore room availability ar suggestion dekhano hobe.

## USP (Alada bhab)
Sudhu current availability dekhay na, borong student der group size, study duration, ebong proximity preferences er upor base kore smart heuristic suggestions dey.

**Value proposition (Keno manush use korbe):** Ekjon final year CS student, Riya, protidin 30 minute study plan korte pare, karon she room khuje ber korte 15 minute waste korar poriborte suggestion theke turonto room peye jay. Ei 15 minute save kore tar project coding ar revision er jonno extra productive time pabe, ja semester er overall GPA te positive impact felbe.

## Target users (Kar jonno)
- Final year CS/Engineering students like Riya
- First-year undergrads je group study space dorkar kore
- Campus facility managers je room status manually update korte chai

## Architecture (Kivabe kaj kore)
React frontend FastAPI backend e REST API call korbe. FastAPI backend SQLite database e room data, booking, ar user preference store korbe. Real-time status update er jonno simple polling mechanism use kora hobe. Admin panel thakbe jate room er status manually update kora jay. Smart suggestion logic holo rule-based heuristic: group size, preferred time slot, ar room capacity er upor base kore room filter kore suggestion dey. ML dependency remove kora hoyeche karon 36 ghontar moddhe training data na thakle model functional hobe na.

## Tech stack (Ki diye banabo)
- Python
- FastAPI
- React
- SQLite
- HTML/CSS/JavaScript

## MVP Scope (Ki ki banabo)
- User login/signup
- Room list with simulated availability status
- Simple booking system for study rooms
- Admin interface to mark room occupied/free
- Rule-based smart suggestion based on group size and preferred time
- Demo script showing booking flow from search to confirmation

## Pitch (Choto kotha)
Assalamu alaikum/Nomoshkar judges. Apnara ki janen koto student protidin tader valuable time nosto kore shudhu matro ekta group study room ba space khujte giye? Amader solution holo CampusSync — ekta sleek web app ja React ar FastAPI diye banano. Eta simulated real-time status dekhanor pashapashi intelligent heuristic suggestions dey jate student life hoye uthe aro productive ar stress-free. 36 ghontar moddhe amra ekta fully functional working demo niye eshechi ja sohoje room booking problem solve korbe.

## Judge Q&A (Bicharoker proshno o uttor)
### Q1: Apnara kivabe verify korben je student ra sotti 15-20 minute room khujte waste kore?
**A:** Idea te bola hoyeche je eta informal interview ba assumption based, official data nai. Amra survey ba interview er through verify korbo bole dhore niyechi, kintu final idea te kono verified data nai.
_Idea te proman nei — jachai koren ba proman joman._

### Q2: Simulated data diye kivabe real-time availability predict korben?
**A:** System real-time sensor data use kore na, baro heuristic algorithm (time-slot matching + occupancy pattern) diye next 2 ghonta er availability predict kore, ebong admin panel theke manual status update kora jay. Demo te mock data use kora hobe.

### Q3: Admin manually room status update korle real-time accuracy kivabe maintain hobe?
**A:** Idea te admin manual update er kotha bola hoyeche, kintu real-time accuracy maintain korar kono specific mechanism ba fallback nai. Eta ekta risk hisebe acknowledged.

### Q4: 36 ghontar moddhe full feature polish kivabe korben?
**A:** MVP scope e login, room list, booking, admin panel, suggestion, demo script ache. Team member kom thakar risk acknowledged, kintu time management plan detail nai.

### Q5: Existing room booking system er sathe difference ki?
**A:** USP holo group size, study duration, proximity preferences er upor base kore smart heuristic suggestions dey, shudhu current availability dekhay na. Kintu existing system er sathe detailed comparison nai.


## Remaining risks (Baki risk)
- Problem er severity unverified, real-world adoption uncertain
- Simulated data real-world accuracy challenge, user trust risk
- Manual admin update depend kore, real-time accuracy simito thakbe
- Team size kom hole 36 ghontar moddhe full feature polish kora challenging
- Existing room booking system er sathe competition ebong differentiation unclear
- Simulated data use korar karone real-world accuracy claim kora jabe na.
- 36 ghontar moddhe full feature polish kora challenging hote pare.
- Team e member kom thakar karone frontend ebong backend development e time management dorkar.
- Admin manually room status update korle real-time accuracy simito thakbe.

## Unverified claims / assumptions (Jachai kora hoyni)
- Student der praye somoy nosto hoy study space khujte giye.
- Campus er resource management system gula ekhon o manual ba inefficient.
- Student ra protidin 15-20 minute room khuje ber korte giye thake (assumption based on informal interview)
- Facility managers manual update er jonno time save hobe (assumption without measurement)
