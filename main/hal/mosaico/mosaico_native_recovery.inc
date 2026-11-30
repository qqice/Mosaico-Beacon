// Explicit console-only RAM reconciliation. No startup caller, persistent waiver,
// arbitrary key export, access keys, CFG commands, or parameter writer.
#include "mosaico_native_recovery_model.h"
#include <esp_ota_ops.h>
namespace {
namespace native_recovery=mosaico_native_recovery;
bool native_read_once(native_recovery::Evidence& e){
 nvs_handle_t h=0;if(nvs_open("gaugecal",NVS_READONLY,&h)!=ESP_OK)return false;
 auto read=[&](const char* key,void* p,size_t n){size_t actual=n;return nvs_get_blob(h,key,p,&actual)==ESP_OK&&actual==n;};
 const bool ok=read("reload_v1",e.reload.data(),28)&&read("fcc_boot_v1",e.cold,48)&&read("fcc_fix_v1",e.runtime,48);
 nvs_close(h);return ok;
}
bool native_evidence_locked(native_recovery::Evidence& e){
 native_recovery::Evidence second{};
 const auto mac=GetHAL().getFactoryMac();
 return native_read_once(e)&&native_read_once(second)&&e.reload==second.reload&&
  mosaico_fcc_limit::equalRecord(e.cold,second.cold)&&mosaico_fcc_limit::equalRecord(e.runtime,second.runtime)&&
  native_recovery::valid(e,mac.data());
}
}
