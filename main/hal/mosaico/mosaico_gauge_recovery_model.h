#pragma once
#include <array>
#include <cstddef>
#include <cstdint>
#include "mosaico_threshold_audit_model.h"
#include "mosaico_gauge_calibration_read_model.h"
#include "mosaico_gauge_public_extra_read_model.h"

// Shared structural checks for the decoded legacy NVS images.
namespace mosaico_gauge_recovery {
inline constexpr size_t fieldCount=131;
struct LayoutField {uint16_t address=0;uint8_t width=0;};
constexpr std::array<LayoutField,fieldCount> publicLayout(){
    std::array<LayoutField,fieldCount> out{};size_t n=0;
    for(const auto& f:mosaico_threshold::fields){
        const bool byte=f.type==mosaico_threshold::Type::U1||f.type==mosaico_threshold::Type::H1;
        out[n++]={static_cast<uint16_t>(f.selector),static_cast<uint8_t>(byte?1:2)};
    }
    for(const auto& f:mosaico_calibration::fields)out[n++]={static_cast<uint16_t>(f.selector),f.width};
    for(const auto& f:mosaico_public_extra::fields)out[n++]={static_cast<uint16_t>(f.selector),f.width};
    for(size_t i=1;i<n;++i){auto f=out[i];size_t j=i;
        while(j&&out[j-1].address>f.address){out[j]=out[j-1];--j;}out[j]=f;
    }
    return out;
}
inline constexpr auto layout=publicLayout();
constexpr bool validCanonicalLayout(){
    if(mosaico_threshold::fieldCount+mosaico_calibration::fieldCount+mosaico_public_extra::fieldCount!=fieldCount)return false;
    for(size_t i=0;i<fieldCount;++i)
        if(!layout[i].address||(layout[i].width!=1&&layout[i].width!=2&&layout[i].width!=4)||
           (i&&layout[i-1].address>=layout[i].address))return false;
    return true;
}
static_assert(validCanonicalLayout(),"fixed sorted unique public131 read-layout only");
enum class Layout:uint8_t {Unknown,Public131V1};
enum class Phase:uint8_t {Original,Pending,Applied,Restoring};
enum class Scale:uint8_t {One=1,Two=2,Four=4};
struct Identity {uint16_t device=0,firmware=0;uint8_t build=0;};
struct Binding {uint8_t bytes[32]{};}; // Opaque nonzero device ID, never a key.
struct Field {uint16_t address=0;uint8_t width=0;uint8_t original[4]{},target[4]{};};
struct Snapshot {
    Identity identity{};Binding binding{};Layout layoutId=Layout::Unknown;
    uint32_t generation=0;Scale scale=Scale::One;uint64_t epoch=0;
    Phase phase=Phase::Original;size_t count=0;Field fields[fieldCount]{};
};
constexpr bool knownIdentity(Identity id){return id.device==0x0220&&id.firmware==0x0003&&id.build==4;}
constexpr bool sameIdentity(Identity a,Identity b){return a.device==b.device&&a.firmware==b.firmware&&a.build==b.build;}
constexpr bool nonzero(const Binding& b){for(auto byte:b.bytes)if(byte)return true;return false;}
constexpr bool sameBinding(const Binding& a,const Binding& b){for(size_t i=0;i<32;++i)if(a.bytes[i]!=b.bytes[i])return false;return true;}
constexpr bool validPhase(Phase p){return p==Phase::Original||p==Phase::Pending||p==Phase::Applied||p==Phase::Restoring;}
constexpr bool validSnapshot(const Snapshot& s){
    if(!knownIdentity(s.identity)||!nonzero(s.binding)||s.layoutId!=Layout::Public131V1||
       !s.generation||s.count!=fieldCount||!validPhase(s.phase)||
       (s.scale!=Scale::One&&s.scale!=Scale::Two&&s.scale!=Scale::Four))return false;
    for(size_t i=0;i<fieldCount;++i){const auto& f=s.fields[i];
        if(f.address!=layout[i].address||f.width!=layout[i].width)return false;
        // Canonical unused bytes prevent multiple encodings of the same value.
        for(size_t j=f.width;j<4;++j)if(f.original[j]||f.target[j])return false;
    }
    return true;
}
constexpr bool advancing(uint64_t before,uint64_t after){return before!=UINT64_MAX&&after>before;}
} // namespace mosaico_gauge_recovery
