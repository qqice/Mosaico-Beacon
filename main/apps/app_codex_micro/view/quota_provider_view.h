/* SPDX-License-Identifier: MIT */
#pragma once
#include <cstdio>
#include <host/quota_monitor.h>
#include "credit_takeover.h"

namespace mosaico_provider {
struct Box { int x,y,w,h; };
constexpr Box dualBattery{421,8,40,40}, dualBolt{391,12,27,27}, dualClock{40,28,400,102};
constexpr int dualRowY(unsigned row) { return row==0 ? 194 : row==1 ? 320 : 381; }
constexpr int awakeCardY(unsigned row) { return row==0 ? 57 : 206; }

// All positions are parent-local; the lock AGY panel starts at screen y=128
// and the awake quota page starts at (20,64).
struct AgeSlot { int right, y, w, h, pitch, iconY; };
constexpr int ageIconSize=28;
constexpr AgeSlot dualCodexAge{438,157,92,31,4,158}, dualAgyAge{438,281,92,31,4,282};
constexpr AgeSlot followCodexAge{438,127,92,28,4,127}, followAgyAge{438,14,92,28,4,14};
constexpr AgeSlot awakeAge{302,0,69,40,3,6};
constexpr Box awakeGroup{14,0,62,39};
constexpr Box awakeTitle(bool hasGroup) { return hasGroup ? Box{82,0,144,40} : Box{14,0,212,40}; }
constexpr Box followAgyTitle{60,9,360,38};
constexpr int dualQuotaRight=287, dualQuotaWidth=175;
constexpr int awakeCodexButtonX=310;
static_assert(awakeGroup.x+awakeGroup.w<awakeTitle(true).x &&
              awakeTitle(true).x+awakeTitle(true).w==awakeTitle(false).x+awakeTitle(false).w &&
              awakeTitle(false).x+awakeTitle(false).w<=awakeAge.right-awakeAge.w &&
              awakeAge.right<awakeCodexButtonX);

struct AgeSample {
    uint32_t epoch=0, secondsAtReceipt=0;
    uint64_t receivedAtUs=0;
    constexpr bool valid(uint64_t nowUs) const {
        return epoch && receivedAtUs && receivedAtUs<=nowUs;
    }
};
constexpr AgeSample codexAgeSample(const QuotaMonitorSnapshot& quota) {
    // A genuine cache revision can outlive the monitor's availability TTL,
    // but another product's bucket is not a Codex observation.
    for (std::size_t i=0; i<quota.bucketCount; ++i)
        if (mosaico_credit::isCodex(quota.buckets[i].id))
            return {quota.capturedEpoch,quota.ageSecondsAtReceipt,quota.receivedAtUs};
    return {};
}
constexpr AgeSample agyAgeSample(const QuotaMonitorSnapshot& quota) {
    const uint32_t observed=quota.agy.observedEpoch;
    if (quota.agy.state==AgyQuotaState::Unavailable || !observed || observed>quota.serverEpoch) return {};
    // Window availability does not change when the observation was made.
    return {observed,quota.serverEpoch-observed,quota.serverReceivedAtUs};
}

enum class AgeState : uint8_t { Hidden, FreshHourglass, AgedMinutes };
struct AgeBadge {
    AgeState state=AgeState::Hidden;
    uint8_t minutes=0;
    uint64_t nextChangeUs=UINT64_MAX;
    constexpr bool sameFace(const AgeBadge& other) const {
        return state==other.state && minutes==other.minutes;
    }
    constexpr std::array<char,5> text() const {
        if (state!=AgeState::AgedMinutes) return {};
        if (minutes==30) return {'3','0','m','+','\0'};
        const char units=static_cast<char>('0'+minutes%10);
        if (minutes<10) return {units,'m'};
        return {static_cast<char>('0'+minutes/10),units,'m'};
    }
};
struct AgeAnchor {
    AgeSample first{};
    bool known=false;
    constexpr void observe(AgeSample sample,uint64_t nowUs) {
        known=sample.valid(nowUs);
        // Repeated replies can carry different server ages. Keep the anchor
        // for the actual sample, not the transport or global cache revision.
        if (known && sample.epoch!=first.epoch) first=sample;
    }
    constexpr AgeBadge badge(uint64_t nowUs) const {
        if (!known || !first.valid(nowUs)) return {};
        const uint64_t ageMs=uint64_t(first.secondsAtReceipt)*1000U+(nowUs-first.receivedAtUs)/1000U;
        const uint64_t minutes=ageMs/60000U;
        if (minutes>=30) return {AgeState::AgedMinutes,30};
        const uint64_t next=first.receivedAtUs+((minutes+1)*60U-first.secondsAtReceipt)*1000000U;
        return {minutes ? AgeState::AgedMinutes : AgeState::FreshHourglass,
                static_cast<uint8_t>(minutes),next};
    }
};

struct Reading {
    bool known=false, stale=false;
    uint16_t bp=0;
    uint32_t reset=0;
};
constexpr Reading present(const QuotaMonitorWindow& w,uint64_t epoch,bool stale) {
    return w.available && w.remainingBasisPoints<=10000 && epoch && w.resetEpoch>epoch ?
        Reading{true,stale,w.remainingBasisPoints,w.resetEpoch} : Reading{};
}
constexpr Reading agy(const AgyQuota& s,unsigned group,unsigned window,uint64_t epoch) {
    if (group>=s.groups.size() || window>=2 || s.state==AgyQuotaState::Unavailable || !s.observedEpoch)
        return {};
    return present(s.groups[group].windows[window],epoch,s.state==AgyQuotaState::Stale);
}
constexpr bool thirdParty(const AgyQuota& s,uint64_t epoch) {
    return agy(s,1,0,epoch).known || agy(s,1,1,epoch).known;
}
constexpr uint16_t roundedTenths(uint16_t bp) {
    return bp>=10000 ? 1000 : static_cast<uint16_t>((bp+5)/10);
}
inline void percent(uint16_t bp, char* out, std::size_t size) {
    const unsigned tenths=roundedTenths(bp);
    std::snprintf(out,size,"%u.%u%%",tenths/10,tenths%10);
}
constexpr unsigned compactBatteryDots(unsigned soc) {
    return soc>=100 ? 15 : soc>=94 ? 14 : (15*soc+99)/100;
}
static_assert(compactBatteryDots(0)==0 && compactBatteryDots(78)==12 && compactBatteryDots(100)==15);
static_assert(roundedTenths(9994)==999 && roundedTenths(9995)==1000);
static_assert(dualBattery.x+dualBattery.w+2<=480 && dualBolt.x+dualBolt.w<dualBattery.x);
static_assert(dualRowY(2)+48+2<=480 && awakeCardY(1)+128<=360);
}
