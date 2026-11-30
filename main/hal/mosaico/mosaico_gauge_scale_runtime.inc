// Read-only legacy ledger classification and an explicit restore-original path.
#include "mosaico_gauge_scale_journal.h"
#include "mosaico_factory_scale_journal.h"
#include "mosaico_gauge_contrast_journal.h"
#include "mosaico_gauge_cold_store_model.h"
#include "mosaico_nand_store.h"
#include "mosaico_native_recovery_model.h"
#include <esp_ota_ops.h>
#include <psa/crypto.h>
#include <memory>
#include <new>

namespace {
namespace gsj2=mosaico_gauge_scale_journal;
namespace gsj3=mosaico_factory_scale_journal;
namespace gct1=mosaico_gauge_contrast_journal;
namespace gcc1=mosaico_legacy_cold;
namespace legacy=mosaico_gauge_recovery;
enum class Ledger { Missing, Original, Pending, Applied, Restoring, Blocked };
std::atomic<bool> legacy_hold{true};
std::atomic<bool> legacy_scanned{false};
std::array<Ledger,4> legacy_states{Ledger::Blocked,Ledger::Blocked,Ledger::Blocked,Ledger::Blocked};
uint8_t legacy_seen=0; // transaction mutex owned; disappearance during one boot is not Missing.
bool legacy_restore_attempted=false;
bool native_evidence_locked(mosaico_native_recovery::Evidence& e);

struct LegacyWorkspace {
    gsj2::Workspace scale{};
    gsj3::StorageWorkspace factory{};
    gsj3::Record factoryNext{};
    gct1::Workspace contrast{};
    gcc1::Pages pages{};
    gcc1::Record cold{};
    legacy::Snapshot original{};
};
const char* legacy_name(Ledger s)
{
    switch(s){
    case Ledger::Missing:return "missing";
    case Ledger::Original:return "original";
    case Ledger::Pending:return "pending";
    case Ledger::Applied:return "applied";
    case Ledger::Restoring:return "restoring";
    default:return "blocked";
    }
}
Ledger legacy_phase(legacy::Phase p)
{
    switch(p){
    case legacy::Phase::Original:return Ledger::Original;
    case legacy::Phase::Pending:return Ledger::Pending;
    case legacy::Phase::Applied:return Ledger::Applied;
    case legacy::Phase::Restoring:return Ledger::Restoring;
    }
    return Ledger::Blocked;
}
bool legacy_unclosed(Ledger s){return s!=Ledger::Missing && s!=Ledger::Original;}
bool legacy_hash(const uint8_t* data,size_t length,gcc1::Digest& out)
{
    size_t used=0;
    return psa_crypto_init()==PSA_SUCCESS &&
        psa_hash_compute(PSA_ALG_SHA_256,data,length,out.data(),out.size(),&used)==PSA_SUCCESS && used==out.size();
}
// GSJ2 reviewed comparison ignores ONLY the autonomous CCOffset byte pair,
// which must be identical in the stored source/target and is never written.
uint32_t legacy_scale_digest(const legacy::Snapshot& s,bool target)
{
    uint32_t crc=0xffffffffU;
    for(const auto& f:s.fields)for(size_t i=0;i<7;++i){
        uint8_t v=i<2?uint8_t(f.address>>(8*i)):i==2?f.width:(target?f.target[i-3]:f.original[i-3]);
        if(f.address==0x9180&&i>=3)v=i==3?0xff:i==4?0xf0:0;
        crc^=v;for(unsigned bit=0;bit<8;++bit)crc=(crc>>1)^((crc&1)?0xedb88320U:0);
    }
    return ~crc;
}
bool legacy_scale_profile(const legacy::Snapshot& s)
{
    const auto& f=s.fields[0];
    if(!(s.scale==legacy::Scale::Two && f.address==0x9180 && f.width==2 &&
        !(f.original[0]==0x80 && !f.original[1]) && std::memcmp(f.original,f.target,4)==0 &&
        legacy_scale_digest(s,false)==0x91336fc0U && legacy_scale_digest(s,true)==0x43de4704U))return false;
    for(const auto& field:s.fields){
        if(std::memcmp(field.original,field.target,field.width)==0)continue;
        // The reviewed GSJ2 and GSJ3 writers owned the same 17 addresses.
        // CRC is a damage check, not permission to restore other addresses.
        const auto found=std::find_if(gsj3::factory::changes.begin(),gsj3::factory::changes.end(),
            [&](const auto& allowed){return allowed.address==field.address;});
        if(found==gsj3::factory::changes.end() || field.width!=found->width)return false;
        const auto before=field.address==0x929d || field.address==0x929f?65U:found->before;
        if(gsj3::factory::raw(field.original,field.width)!=before ||
           gsj3::factory::raw(field.target,field.width)!=found->after)return false;
    }
    return true;
}
bool legacy_cold_receipt(const gcc1::Digest& expected,bool close)
{
    // A closure is for this exact immutable NAND record only. Never touch raw NAND.
    nvs_handle_t h=0;
    if(nvs_open("gcontrast",close?NVS_READWRITE:NVS_READONLY,&h)!=ESP_OK)return false;
    esp_err_t rc=ESP_OK;
    if(close){
        rc=nvs_set_blob(h,"gcc1_closed",expected.data(),expected.size());
        if(rc==ESP_OK)rc=nvs_commit(h);
    }
    gcc1::Digest readback{};
    size_t size=readback.size();
    if(rc==ESP_OK)rc=nvs_get_blob(h,"gcc1_closed",readback.data(),&size);
    nvs_close(h);
    return rc==ESP_OK && size==readback.size() && readback==expected;
}
bool legacy_media_safe()
{
    uint16_t mv=0,temp=0;
    std::lock_guard<std::mutex> lock(battery_mutex);
    return gauge && gauge_word(8,mv) && gauge_word(6,temp) && mv>=3500 && mv<=4350 && temp>=2832 && temp<=3131;
}
void legacy_scan(LegacyWorkspace& w)
{
    const auto mac=GetHAL().getFactoryMac();
    const auto s=gsj2::loadNvs(mac,w.scale);
    const auto f=gsj3::loadNvs(mac,w.factory);
    const auto c=gct1::loadNvs(mac,w.contrast);
    const auto* scale=s==gsj2::Status::Ready?&w.scale.loaded.records[size_t(w.scale.loaded.selected)].snapshot:nullptr;
    const auto* factory=f==gsj3::Status::Ready?&w.factory.loaded.records[size_t(w.factory.loaded.selected)].snapshot:nullptr;
    const auto* parent=c==gct1::Status::Ready?&w.contrast.loaded.records[size_t(w.contrast.loaded.selected)]:nullptr;
    legacy_states={
        s==gsj2::Status::Missing?Ledger::Missing:scale&&legacy_scale_profile(*scale)?legacy_phase(scale->phase):Ledger::Blocked,
        f==gsj3::Status::Missing?Ledger::Missing:factory?legacy_phase(factory->phase):Ledger::Blocked,
        c==gct1::Status::Missing?Ledger::Missing:parent?legacy_phase(parent->phase):Ledger::Blocked,
        Ledger::Blocked
    };
    const auto nand=MosaicoNandStore::readLegacyGauge(w.pages,legacy_media_safe());
    gcc1::Mac physical{};
    if(nand.error==ESP_OK && nand.cleanupError==ESP_OK && nand.stage==MosaicoNandStore::Stage::Complete &&
       esp_read_mac(physical.data(),ESP_MAC_EFUSE_FACTORY)==ESP_OK &&
       std::any_of(physical.begin(),physical.end(),[](auto v){return v!=0;}) && !(physical[0]&1)) {
        const auto cold=gcc1::load(w.pages,physical,w.cold,legacy_hash);
        if(cold==gcc1::Status::Missing)legacy_states[3]=Ledger::Missing;
        else if(cold==gcc1::Status::Paired && parent && gcc1::matchesSource(w.cold,*parent,legacy_hash)) {
            const auto delta=parent->generation-w.cold.generation;
            if(parent->phase==legacy::Phase::Original &&
               ((w.cold.phase==7 && (delta==3 || delta==4)) ||
                (w.cold.phase!=8 && delta==4 && legacy_cold_receipt(w.cold.fingerprint,false))))
                legacy_states[3]=Ledger::Original;
            else if(w.cold.phase!=7 && w.cold.phase!=8) {
                // Only known applied or already-owned restore pairs may write.
                if(parent->phase==legacy::Phase::Applied && delta==2 &&
                   (w.cold.phase==1 || w.cold.phase==2 || w.cold.phase==4 || w.cold.phase==5))
                    legacy_states[3]=Ledger::Applied;
                else if(parent->phase==legacy::Phase::Restoring && delta==3 && w.cold.phase==6)
                    legacy_states[3]=Ledger::Restoring;
            }
        }
    }
    for(unsigned i=0;i<legacy_states.size();++i){
        if(legacy_states[i]==Ledger::Missing && (legacy_seen&(1u<<i)))legacy_states[i]=Ledger::Blocked;
        if(legacy_states[i]!=Ledger::Missing)legacy_seen|=1u<<i;
    }
    legacy_hold.store(std::any_of(legacy_states.begin(),legacy_states.end(),legacy_unclosed),std::memory_order_release);
}
bool legacy_runtime_safe()
{
    const auto* running=esp_ota_get_running_partition();
    esp_ota_img_states_t state{};
    const auto p=GetNetworkQuota().powerStats();
    const auto b=GetCodexMicroBle().diagnostics();
    return running && esp_ota_get_state_partition(running,&state)==ESP_OK && state==ESP_OTA_IMG_VALID &&
        !MosaicoOta::busy() && !MosaicoOta::healthPending() && p.phase==2 && !p.wifiRunning &&
        !b.advertising && !b.connected;
}
bool legacy_physical(uint16_t& op)
{
    uint16_t mv=0,temp=0,current=0,average=0;
    return gauge && legacy_runtime_safe() && gauge_word(0x3a,op) && !(op&1) && (op&0x20) &&
        gauge_word(8,mv) && mv>=3500 && mv<=4350 && gauge_word(6,temp) && temp>=2832 && temp<=3131 &&
        gauge_word(0x0c,current) && int16_t(current)>=-260 && int16_t(current)<=260 &&
        gauge_word(0x14,average) && int16_t(average)>=-260 && int16_t(average)<=260;
}
bool legacy_identity()
{
    Hal::GaugeEngineSnapshot id{};
    gauge_engine_locked(id,mosaico_gauge_status::Explicit,0);
    constexpr auto mask=mosaico_gauge_engine::Identity|mosaico_gauge_engine::DefinitionMatch;
    return (id.validMask&mask)==mask && gauge_identity();
}
bool legacy_read(const legacy::Field& f,uint8_t (&raw)[4])
{
    for(unsigned pass=0;pass<2;++pass){
        uint8_t block[36]{};
        bool ok=false;
        for(const auto& a:mosaico_threshold::fields)if(uint16_t(a.selector)==f.address)ok=gauge_threshold_read(a.selector,block);
        for(const auto& a:mosaico_calibration::fields)if(uint16_t(a.selector)==f.address)ok=gauge_calibration_read(a.selector,block);
        for(const auto& a:mosaico_public_extra::fields)if(uint16_t(a.selector)==f.address)ok=gauge_public_extra_read(a.selector,block);
        if(!ok || block[0]!=uint8_t(f.address) || block[1]!=uint8_t(f.address>>8) || block[35]!=36 ||
           block[34]!=mosaico_gauge::macChecksum(block,34) || (pass && std::memcmp(raw,block+2,f.width)))return false;
        std::memcpy(raw,block+2,f.width);
    }
    return true;
}
bool legacy_observe(const legacy::Snapshot& s,bool requireOriginal,bool& dirty)
{
    dirty=false;
    for(const auto& f:s.fields){
        uint8_t raw[4]{};
        if(!legacy_read(f,raw))return false;
        if(f.address==0x9180){
            if(raw[0]==0x80 && !raw[1])return false;
            continue; // Autonomous CCOffset is never a restore target.
        }
        const bool original=std::memcmp(raw,f.original,f.width)==0;
        if(!original && (requireOriginal || std::memcmp(raw,f.target,f.width)))return false;
        dirty|=!original;
    }
    return true;
}
bool legacy_restore_fields(const legacy::Snapshot& s,uint16_t capacity)
{
    uint16_t op=0;
    if(!legacy_physical(op) || !legacy_identity() || !gauge_sealed_prior_verified())return false;
    const auto sec=(op>>1)&3;
    if(sec==3){
        if(op&0x0400)return false;
        gauge_delay_ms(5000);
        if(!legacy_physical(op) || ((op>>1)&3)!=3 || (op&0x0400) ||
           !gauge_access_word(AccessWord::UnsealFirst) || !gauge_access_word(AccessWord::UnsealSecond) ||
           !gauge_wait_security(2))return false;
        gauge_delay_ms(5000);
        if(!legacy_physical(op) || ((op>>1)&3)!=2 || (op&0x0400) ||
           !gauge_access_word(AccessWord::Full) || !gauge_access_word(AccessWord::Full) ||
           !gauge_wait_security(1))return false;
    }else if(sec!=1)return false;
    bool dirty=false;
    if(!legacy_observe(s,false,dirty)){
        // Only reseal on a known non-CFG state; never commit an unknown image.
        if(legacy_physical(op) && mosaico_gauge::configExitAccepted(op) && ((op>>1)&3)==1 &&
           gauge_access_word(AccessWord::Seal))(void)gauge_wait_security(3);
        return false;
    }
    if(!legacy_physical(op) || ((op>>1)&3)!=1)return false;
    if(dirty){
        if(!(op&0x0400) && (!gauge_control(GaugeCommand::EnterConfig) || !gauge_wait_config(true)))return false;
        for(const auto& f:s.fields){
            if(f.address==0x9180 || std::memcmp(f.original,f.target,f.width)==0)continue;
            uint8_t raw[4]{};
            if(!legacy_read(f,raw))return false;
            if(std::memcmp(raw,f.original,f.width)==0)continue;
            if(std::memcmp(raw,f.target,f.width) || !legacy_physical(op) || ((op>>1)&3)!=1 || !(op&0x0400))return false;
            uint8_t packet[7]={0x3e,uint8_t(f.address),uint8_t(f.address>>8)};
            std::memcpy(packet+3,f.original,f.width);
            gauge_feed();
            if(i2c_master_transmit(gauge,packet,3+f.width,20)!=ESP_OK)return false;
            gauge_delay_ms(1);
            const uint8_t commit[]={0x60,mosaico_gauge::macChecksum(packet+1,2+f.width),uint8_t(4+f.width)};
            if(i2c_master_transmit(gauge,commit,sizeof(commit),20)!=ESP_OK)return false;
            gauge_delay_ms(20);
            if(!legacy_read(f,raw) || std::memcmp(raw,f.original,f.width))return false;
        }
    }
    if(!legacy_observe(s,true,dirty) || !legacy_physical(op))return false;
    if((op&0x0400) && !gauge_exit_config())return false;
    if(!legacy_physical(op) || !mosaico_gauge::configExitAccepted(op))return false;
    if(((op>>1)&3)==1 &&
       (!legacy_observe(s,true,dirty) || !gauge_access_word(AccessWord::Seal) || !gauge_wait_security(3)))return false;
    uint16_t rm=0,soc=0;
    if(!legacy_physical(op) || !mosaico_gauge::configExitAccepted(op) || ((op>>1)&3)!=3 ||
       !legacy_identity() || !gauge_standard_matches({capacity,capacity}) ||
       !gauge_word(0x10,rm) || !gauge_word(0x2c,soc) || rm>capacity || soc>100)return false;
    const int diff=int(rm)*100-int(soc)*int(capacity);
    return diff>=-int(capacity)*10 && diff<=int(capacity)*10;
}
bool legacy_set_phase(LegacyWorkspace& w,unsigned which,legacy::Phase phase)
{
    // Alternate-slot commit and readback in the original format.
    const auto step=[&](auto& p,uint32_t& generation,uint64_t& epoch){
        if(generation==UINT32_MAX || epoch==UINT64_MAX)return false;
        p=phase;++generation;++epoch;return true;
    };
    if(which==0){
        auto& record=w.scale.scratch;
        record=w.scale.loaded.records[size_t(w.scale.loaded.selected)];
        auto& x=record.snapshot;
        return step(x.phase,x.generation,x.epoch) && gsj2::saveNvs(record,{true,true,true},w.scale)==gsj2::Status::Ready;
    }
    if(which==1){
        auto& record=w.factoryNext;
        record=w.factory.loaded.records[size_t(w.factory.loaded.selected)];
        auto& x=record.snapshot;
        return step(x.phase,x.generation,x.epoch) && gsj3::saveNvs(record,{true,true,true},w.factory)==gsj3::Status::Ready;
    }
    auto record=w.contrast.loaded.records[size_t(w.contrast.loaded.selected)];
    return step(record.phase,record.generation,record.epoch) &&
        gct1::saveNvs(record,{true,true,true},w.contrast)==gct1::Status::Ready;
}
bool normal_gauge_fence_locked(){return !legacy_hold.load(std::memory_order_acquire);}
bool legacy_gauge_scanned(){return legacy_scanned.load(std::memory_order_acquire);}
}

void Hal::gaugeLegacyInitialize()
{
    if(legacy_gauge_scanned())return;
    NormalGaugeStorageLease lease;
    if(!lease.held)return;
    std::lock_guard<std::recursive_mutex> transaction(gauge_transaction_mutex);
    if(legacy_gauge_scanned())return;
    auto* mem=heap_caps_malloc(sizeof(LegacyWorkspace),MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT);
    if(!mem)return;
    auto* work=new(mem) LegacyWorkspace{};
    legacy_scan(*work);
    uint16_t target=0;
    (void)gauge_load_normal_target(target); // Preserve the normal_mah cache, not a units attestation.
    legacy_scanned.store(true,std::memory_order_release);
    work->~LegacyWorkspace();
    heap_caps_free(mem);
}

bool Hal::gaugeScaleTrialActive() const {return legacy_hold.load(std::memory_order_acquire);}

bool Hal::gaugeLegacyRecovery(bool restore,char* details,size_t size)
{
    auto report=[&](bool ok,const char* reason){
        std::snprintf(details,size,"reason=%s GSJ2=%s GSJ3=%s GCT1=%s GCC1=%s protected=%d",
            reason,legacy_name(legacy_states[0]),legacy_name(legacy_states[1]),legacy_name(legacy_states[2]),
            legacy_name(legacy_states[3]),legacy_hold.load());
        return ok;
    };
    if(!restore){
        std::lock_guard<std::recursive_mutex> transaction(gauge_transaction_mutex);
        return report(true,"cached_read_only");
    }
    NormalGaugeStorageLease lease;
    std::lock_guard<std::recursive_mutex> transaction(gauge_transaction_mutex);
    if(!lease.held || !legacy_runtime_safe() || legacy_restore_attempted)return report(false,"recovery_not_admitted");
    void* mem=heap_caps_malloc(sizeof(LegacyWorkspace),MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT);
    if(!mem)return report(false,"workspace_unavailable");
    auto destroy=[](LegacyWorkspace* p){p->~LegacyWorkspace();heap_caps_free(p);};
    std::unique_ptr<LegacyWorkspace,decltype(destroy)> work(new(mem) LegacyWorkspace{},destroy);
    auto& w=*work;
    legacy_scan(w);
    if(std::any_of(legacy_states.begin(),legacy_states.end(),[](auto s){return s==Ledger::Blocked;}))
        return report(false,"record_or_pair_untrusted_no_writes");
    unsigned which=3,count=0;
    for(unsigned i=0;i<3;++i)if(legacy_unclosed(legacy_states[i])){which=i;++count;}
    const bool cold=legacy_unclosed(legacy_states[3]);
    if(count!=1 || (cold&&which!=2))return report(false,"no_unique_unclosed_record");
    if(cold){
        mosaico_native_recovery::Evidence e{};
        const auto mac=getFactoryMac();
        if(!native_evidence_locked(e) || !mosaico_native_recovery::exact(e,mac.data()))
            return report(false,"cold_device_history_untrusted");
    }
    auto& source=w.original;
    if(which==0)source=w.scale.loaded.records[size_t(w.scale.loaded.selected)].snapshot;
    else if(which==1)source=w.factory.loaded.records[size_t(w.factory.loaded.selected)].snapshot;
    else {
        const auto& record=w.contrast.loaded.records[size_t(w.contrast.loaded.selected)];
        const uint16_t config=record.arm==gct1::Arm::C?0x112a:0x102a;
        size_t offset=0;
        for(size_t i=0;i<legacy::layout.size();++i){
            const auto& field=legacy::layout[i];auto& out=source.fields[i];
            out.address=field.address;out.width=field.width;
            std::memcpy(out.original,record.source.data()+offset,field.width);
            std::memcpy(out.target,out.original,field.width);
            if(gct1::owned(field.address)){
                const uint16_t target=field.address==0x929b?config:65;
                out.target[0]=uint8_t(target>>8);out.target[1]=uint8_t(target);
            }
            offset+=field.width;
        }
    }
    {
        std::lock_guard<std::mutex> battery(battery_mutex);
        uint16_t op=0;
        if(!legacy_physical(op) || !legacy_identity() || !gauge_sealed_prior_verified())
            return report(false,"identity_or_power_not_safe");
        legacy_restore_attempted=true;
        const auto coldFingerprint=w.cold.fingerprint;
        if((legacy_states[which]!=Ledger::Restoring && !legacy_set_phase(w,which,legacy::Phase::Restoring)) ||
           !legacy_restore_fields(source,which==0?65:3000) ||
           !legacy_set_phase(w,which,legacy::Phase::Original) ||
           (cold&&!legacy_cold_receipt(coldFingerprint,true)))
            return report(false,"restore_unverified_no_retry");
        battery_sample_us=0;
    }
    legacy_scan(w);
    return report(!gaugeScaleTrialActive(),gaugeScaleTrialActive()?"closed_but_still_protected":"original_verified_and_sealed");
}
