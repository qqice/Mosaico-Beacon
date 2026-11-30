/* SPDX-License-Identifier: MIT */
#pragma once
#include <host/quota_monitor.h>

namespace mosaico_provider {
struct Box { int x,y,w,h; };
constexpr Box dualBattery{421,8,40,40}, dualBolt{391,12,27,27}, dualClock{40,28,400,102};
constexpr int dualRowY(unsigned row) { return row==0 ? 194 : row==1 ? 320 : 381; }
constexpr int awakeCardY(unsigned row) { return row==0 ? 57 : 206; }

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
    return bp>=10000 ? 1000 : bp>=9995 ? 999 : static_cast<uint16_t>((bp+5)/10);
}
constexpr unsigned compactBatteryDots(unsigned soc) {
    return soc>=100 ? 15 : soc>=94 ? 14 : (15*soc+99)/100;
}
static_assert(compactBatteryDots(0)==0 && compactBatteryDots(78)==12 && compactBatteryDots(100)==15);
static_assert(roundedTenths(9999)==999 && roundedTenths(10000)==1000);
static_assert(dualBattery.x+dualBattery.w+2<=480 && dualBolt.x+dualBolt.w<dualBattery.x);
static_assert(dualRowY(2)+48+2<=480 && awakeCardY(1)+128<=360);
}
