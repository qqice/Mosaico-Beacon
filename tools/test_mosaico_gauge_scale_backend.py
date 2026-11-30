"""Shared freestanding RV32 fixture support for retained host tests."""
from pathlib import Path
import os,re,struct
import shutil

ROOT=Path(__file__).resolve().parents[1]
CLANG=Path('C:/Espressif/tools/esp-clang/esp-21.1.3_20260408/esp-clang/bin/clang++.exe')
if os.name!='nt':
 CLANG=Path(shutil.which('clang++') or CLANG)
HEADERS={
'cstdint':'''#pragma once
typedef unsigned char uint8_t;typedef signed char int8_t;typedef unsigned short uint16_t;typedef short int16_t;typedef unsigned int uint32_t;typedef int int32_t;typedef unsigned long long uint64_t;typedef long long int64_t;
#define UINT32_MAX 0xffffffffU
#define UINT64_MAX 0xffffffffffffffffULL
namespace std {using ::uint8_t;using ::uint16_t;using ::uint32_t;using ::uint64_t;using ::int8_t;using ::int16_t;using ::int32_t;using ::int64_t;}
''',
'cstddef':'''#pragma once
typedef __SIZE_TYPE__ size_t;
#define offsetof(T,M) __builtin_offsetof(T,M)
namespace std {using ::size_t;}
''',
'array':'''#pragma once
#include <cstddef>
namespace std {template<class T,size_t N>struct array{T values[N];constexpr T& operator[](size_t i){return values[i];}constexpr const T& operator[](size_t i)const{return values[i];}constexpr T* data(){return values;}constexpr const T* data()const{return values;}constexpr size_t size()const{return N;}constexpr T* begin(){return values;}constexpr T* end(){return values+N;}constexpr const T* begin()const{return values;}constexpr const T* end()const{return values+N;}constexpr bool operator==(const array& b)const{for(size_t i=0;i<N;++i)if(values[i]!=b.values[i])return false;return true;}constexpr bool operator!=(const array& b)const{return !(*this==b);}};}
''',
'atomic':'''#pragma once
namespace std {enum memory_order {memory_order_acquire,memory_order_release};template<class T>struct atomic {T value;constexpr atomic(T v):value(v){};void store(T v,memory_order){value=v;}T load(memory_order)const{return value;}};}
''',
'mutex':'''#pragma once
namespace std {struct mutex{void lock(){}void unlock(){}bool try_lock(){return true;}};using recursive_mutex=mutex;struct try_to_lock_t{};inline constexpr try_to_lock_t try_to_lock{};template<class T>struct lock_guard{explicit lock_guard(T&){};};template<class T>struct unique_lock{explicit unique_lock(T&){}unique_lock(T&,try_to_lock_t){}bool owns_lock()const{return true;}void unlock(){}void lock(){}};}
''',
'new':'''#pragma once
#include <cstddef>
inline void* operator new(size_t,void* p)noexcept{return p;}
''',
'algorithm':'''#pragma once
namespace std {template<class T>constexpr T min(T a,T b){return a<b?a:b;}}
''',
'cstdio':'''#pragma once
#include <cstddef>
namespace std {int snprintf(char*,size_t,const char*,...);}
''',
'cstring':'''#pragma once
#include <cstddef>
extern "C" void* memcpy(void*,const void*,size_t);extern "C" void* memset(void*,int,size_t);extern "C" int memcmp(const void*,const void*,size_t);
namespace std {using ::memcpy;using ::memset;using ::memcmp;size_t strlen(const char*);int strcmp(const char*,const char*);int strncmp(const char*,const char*,size_t);}
''',
 'type_traits':'''#pragma once
namespace std {template<class T>struct is_trivial {static constexpr bool value=__is_trivial(T);};template<class T>struct is_standard_layout {static constexpr bool value=__is_standard_layout(T);};}
''',
'nvs.h':'''#pragma once
#include <cstddef>
using nvs_handle_t=unsigned;
using esp_err_t=int;
constexpr int ESP_OK=0,ESP_ERR_NVS_NOT_FOUND=1,NVS_READWRITE=1;
struct nvs_stats_t {size_t used_entries,free_entries,available_entries,total_entries,namespace_count;};
int nvs_get_stats(const char*,nvs_stats_t*);
int nvs_open(const char*,int,nvs_handle_t*);int nvs_get_blob(nvs_handle_t,const char*,void*,size_t*);int nvs_set_blob(nvs_handle_t,const char*,const void*,size_t);int nvs_commit(nvs_handle_t);void nvs_close(nvs_handle_t);
'''}
MOCKS=r'''
extern "C" void* memcpy(void* d,const void* s,size_t n){for(size_t i=0;i<n;++i)static_cast<uint8_t*>(d)[i]=static_cast<const uint8_t*>(s)[i];return d;}
extern "C" void* memset(void* d,int v,size_t n){for(size_t i=0;i<n;++i)static_cast<uint8_t*>(d)[i]=uint8_t(v);return d;}
extern "C" int memcmp(const void* a,const void* b,size_t n){for(size_t i=0;i<n;++i){int d=static_cast<const uint8_t*>(a)[i]-static_cast<const uint8_t*>(b)[i];if(d)return d;}return 0;}
namespace std {
size_t strlen(const char* s){size_t n=0;while(s[n])++n;return n;}
int strcmp(const char*a,const char*b){while(*a&&*a==*b){++a;++b;}return uint8_t(*a)-uint8_t(*b);}
int strncmp(const char*a,const char*b,size_t n){for(size_t i=0;i<n;++i){int d=uint8_t(a[i])-uint8_t(b[i]);if(d||!a[i])return d;}return 0;}
int snprintf(char*out,size_t cap,const char* f,...){
 __builtin_va_list ap;__builtin_va_start(ap,f);size_t count=0;
 auto emit=[&](char c){if(count+1<cap)out[count]=c;++count;};
 while(*f){if(*f!='%'){emit(*f++);continue;}++f;bool zero=false;int width=0,length=0;
  if(*f=='0'){zero=true;++f;}if(*f=='*'){width=__builtin_va_arg(ap,int);++f;}else while(*f>='0'&&*f<='9'){width=width*10+*f++-'0';}
  while(*f=='l'){++length;++f;}char type=*f++;
  if(type=='s'){const char* s=__builtin_va_arg(ap,const char*);while(*s)emit(*s++);continue;}
  bool neg=false;uint64_t value=0;
  if(type=='d'){int64_t v=length>1?__builtin_va_arg(ap,long long):length?__builtin_va_arg(ap,long):__builtin_va_arg(ap,int);neg=v<0;value=neg?uint64_t(-v):uint64_t(v);}
  else value=length>1?__builtin_va_arg(ap,unsigned long long):length?__builtin_va_arg(ap,unsigned long):__builtin_va_arg(ap,unsigned);
  char buf[32];unsigned n=0,base=type=='x'?16:10;do{unsigned v=value%base;buf[n++]=v<10?'0'+v:'a'+v-10;value/=base;}while(value);
  if(neg)emit('-');while(int(n)<width-- )emit(zero?'0':' ');while(n)emit(buf[--n]);
 }
 __builtin_va_end(ap);if(cap)out[count<cap?count:cap-1]=0;return int(count);
}
}
'''
RV_SUPPORT=r'''
extern "C" uint64_t __udivdi3(uint64_t a,uint64_t b){uint64_t r=0,q=0;for(int i=63;i>=0;--i){r=(r<<1)|((a>>i)&1);if(r>=b){r-=b;q|=uint64_t(1)<<i;}}return q;}
extern "C" uint64_t __umoddi3(uint64_t a,uint64_t b){uint64_t r=0;for(int i=63;i>=0;--i){r=(r<<1)|((a>>i)&1);if(r>=b)r-=b;}return r;}
'''

TRANSPORT=ROOT/"main/debug/serial_debug_transport.h"

def extract(source, signature):
    start = source.index(signature)
    opening = source.index('{', start)
    depth = 1
    tokens = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|//[^\n]*|/\*.*?\*/|[{}]''', re.S)
    for token in tokens.finditer(source, opening + 1):
        if token.group() == '{':
            depth += 1
        elif token.group() == '}':
            depth -= 1
        if not depth:
            return source[start:token.end()]
    raise AssertionError('unterminated ' + signature)


SUPPORT = r'''
#include <cstdint>
#include <cstddef>
#include <cstring>
extern "C" void* memcpy(void* a,const void* b,size_t n){for(size_t i=0;i<n;++i)static_cast<char*>(a)[i]=static_cast<const char*>(b)[i];return a;}
extern "C" void* memset(void* a,int c,size_t n){for(size_t i=0;i<n;++i)static_cast<char*>(a)[i]=char(c);return a;}
extern "C" int memcmp(const void* a,const void* b,size_t n){for(size_t i=0;i<n;++i)if(static_cast<const unsigned char*>(a)[i]!=static_cast<const unsigned char*>(b)[i])return 1;return 0;}
int errno=0;
namespace std {
size_t strlen(const char* p){size_t n=0;while(p[n])++n;return n;}
int strcmp(const char* a,const char* b){while(*a&&*a==*b){++a;++b;}return uint8_t(*a)-uint8_t(*b);}
int strncmp(const char* a,const char* b,size_t n){for(size_t i=0;i<n;++i){const int d=uint8_t(a[i])-uint8_t(b[i]);if(d||!a[i])return d;}return 0;}
unsigned long strtoul(const char* value,char** end,int base){uint32_t n=0;const char* p=value;bool overflow=false;
 if(base!=10){errno=22;*end=const_cast<char*>(value);return 0;}
 while(*p>='0'&&*p<='9'){const uint32_t digit=uint32_t(*p-'0');if(n>(0xffffffffU-digit)/10)overflow=true;else if(!overflow)n=n*10+digit;++p;}
 *end=const_cast<char*>(p);if(overflow){errno=34;return 0xffffffffU;}return n;
}
}
static bool delimiter(char c,const char* list){for(;*list;++list)if(c==*list)return true;return false;}
extern "C" char* strtok_r(char* text,const char* delimiters,char** saved){char* p=text?text:*saved;if(!p)return nullptr;
 while(*p&&delimiter(*p,delimiters))++p;if(!*p){*saved=p;return nullptr;}
 char* token=p;while(*p&&!delimiter(*p,delimiters))++p;if(*p)*p++=0;*saved=p;return token;
}
'''

def elf_symbols(elf):
    offset = struct.unpack_from('<I', elf, 32)[0]
    size, count = struct.unpack_from('<HH', elf, 46)
    symbols = {}
    for index in range(count):
        section = struct.unpack_from('<10I', elf, offset + index * size)
        if section[1] != 2:
            continue
        strings = struct.unpack_from('<10I', elf, offset + section[6] * size)
        names = elf[strings[4]:strings[4] + strings[5]]
        for pos in range(section[4], section[4] + section[5], section[9]):
            name, value, _, _, _, _ = struct.unpack_from('<IIIBBH', elf, pos)
            symbols[names[name:].split(b'\0', 1)[0].decode()] = value
    return symbols
