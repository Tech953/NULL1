#ifndef _WIN32
#define _POSIX_C_SOURCE 200809L
#endif
#include "platform.h"
#include <ctype.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#ifndef _WIN32
#include <sys/select.h>
#include <stdatomic.h>
#endif
#include "assets.inc"

const char trackport_feature_markers[] =
    "X-Proxy-Enabled /api/proxy-test /api/youtube-search "
    "X-Trackport-Backup-Route X-Trackport-Route youtube:player_client "
    "X-Proxy-Second-Enabled X-Proxy-Second-Url second proxy "
    "X-Trackport-Cookies /api/cookies Netscape cookies.txt";

#define REQUEST_CAP 16384
#define URL_CAP 12288
#define AUDIO_LIMIT (256*1024*1024)
#define JSON_LIMIT (1024*1024)
#define COOKIES_LIMIT (256*1024)
static char authority[64],origin[84];
#ifdef _WIN32
static volatile LONG workers=0,stopping=0;
#ifdef __TINYC__
/* TinyCC's Windows import library can bind InterlockedExchangeAdd as a
   required kernel32 export on systems where that entry point is unavailable.
   Use the x86/x64 atomic instruction directly so the EXE has no such import. */
static LONG counter_add(volatile LONG *target,LONG value) {
    __asm__ __volatile__("lock xaddl %0, %1"
        : "+r"(value), "+m"(*target)
        :
        : "memory");
    return value;
}
#define ADD(p,x) counter_add((p),(x))
#else
#define ADD(p,x) InterlockedExchangeAdd((p),(x))
#endif
#define VALUE(p) InterlockedCompareExchange((p),0,0)
#else
static _Atomic int workers=0,stopping=0;
#define ADD(p,x) atomic_fetch_add((p),(x))
#define VALUE(p) atomic_load(p)
#endif

/* Backup route memory: after a proxy failure and a direct success, the next
   few requests try the direct backup route first and then check the proxy
   again. It is used only when the backup route option is on, and it lasts
   for this server session only. Concurrent requests may race on the count;
   the heuristic tolerates that. */
#define ROUTE_SKIP_LIMIT 4
#ifdef _WIN32
static volatile LONG route_skip=0;
#else
static _Atomic int route_skip=0;
#endif
static int take_direct_first(void) {
    if(VALUE(&route_skip)<=0)return 0;
    ADD(&route_skip,-1);
    return 1;
}
static void remember_route(int direct_first,int direct) {
    if(direct_first){
        if(!direct)ADD(&route_skip,-VALUE(&route_skip));
    }else if(direct){
        ADD(&route_skip,ROUTE_SKIP_LIMIT-VALUE(&route_skip));
    }
}
/* Proxy settings arrive on every request. When they change (URL,
   credentials, or proxy on/off), forget the remembered direct route so a
   new or restarted proxy is tried first. */
static char route_proxy_key[1024];
static int route_proxy_on=0,route_proxy_known=0;
#ifdef _WIN32
static volatile LONG route_lock=0;
#else
static _Atomic int route_lock=0;
#endif
static int lock_route(void) {
    for(int i=0;i<100000;i++){
        if(ADD(&route_lock,1)==0)return 1;
        ADD(&route_lock,-1);
    }
    return 0;
}
static void note_proxy_settings(const struct Proxy *proxy,const struct Proxy *second) {
    char key[1024];
    const int on=proxy&&proxy->url;
    key[0]=0;
    if(on){
        const struct Proxy *s=second&&second->url?second:NULL;
        int n=format_text(key,sizeof(key),"%s\n%s\n%s\n%s\n%s\n%s",
            proxy->url,proxy->user?proxy->user:"",proxy->pass?proxy->pass:"",
            s?s->url:"",s&&s->user?s->user:"",s&&s->pass?s->pass:"");
        if(n<=0||n>=(int)sizeof(key))return;
    }
    if(!lock_route())return;
    if(!route_proxy_known||on!=route_proxy_on||strcmp(key,route_proxy_key)){
        route_proxy_known=1;route_proxy_on=on;
        memcpy(route_proxy_key,key,strlen(key)+1);
        ADD(&route_skip,-VALUE(&route_skip));
    }
    ADD(&route_lock,-1);
}

/* YouTube cookies file: sign-in data for yt-dlp, stored for this server
   session only. Guarded by route_lock. The file is deleted when the page
   removes the cookies, when the session ends, and when the process exits. */
static char cookie_path[1024];
static int cookie_ready=0;
static void forget_cookies(void) {
    if(!lock_route())return;
    cookie_ready=0;cookie_path[0]=0;
    cookie_file_discard();
    ADD(&route_lock,-1);
}
static int store_cookies(const char *data,size_t length) {
    char path[1024];
    if(!lock_route())return 0;
    int ok=cookie_file_store(data,length,path,sizeof(path))==0;
    if(ok){cookie_ready=1;memcpy(cookie_path,path,strlen(path)+1);}
    ADD(&route_lock,-1);
    return ok;
}
static int current_cookie_file(char *out,size_t cap) {
    if(!lock_route())return 0;
    int ready=cookie_ready&&cookie_path[0]&&strlen(cookie_path)<cap;
    if(ready)memcpy(out,cookie_path,strlen(cookie_path)+1);
    ADD(&route_lock,-1);
    return ready;
}
/* Netscape cookies.txt: at least one cookie line, and every non-comment line
   has seven tab-separated fields. Lines that start with #HttpOnly_ hold
   cookies; other lines that start with # are comments. */
static int cookies_format_ok(const char *text,size_t length) {
    size_t i=0;int cookies=0;
    while(i<length){
        size_t start=i;
        while(i<length&&text[i]!='\n')i++;
        size_t end=i;
        if(i<length)i++;
        if(end>start&&text[end-1]=='\r')end--;
        if(end==start)continue;
        if(text[start]=='#'&&!((end-start)>=10&&!memcmp(text+start,"#HttpOnly_",10)))continue;
        int fields=1;
        for(size_t j=start;j<end;j++)if(text[j]=='\t')fields++;
        if(fields!=7)return 0;
        cookies=1;
    }
    return cookies;
}

static int send_all(Conn c,const void *data,int n) {
    const char *p=data;
    while(n>0){int sent=send(c,p,n,0);if(sent<=0)return 0;p+=sent;n-=sent;}return 1;
}
static int headers(Conn c,int status,const char *reason,const char *type,int n,const char *codec,const char *route) {
    char h[1024],route_header[64];
    route_header[0]=0;
    if(route){
        int rn=format_text(route_header,sizeof(route_header),"X-Trackport-Route: %s\r\n",route);
        if(rn<=0||rn>=(int)sizeof(route_header))return 0;
    }
    int len=format_text(h,sizeof(h),
        "HTTP/1.1 %d %s\r\nContent-Type: %s\r\nContent-Length: %d\r\n%s"
        "Connection: close\r\n%sCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n"
        "Referrer-Policy: no-referrer\r\nX-Frame-Options: DENY\r\n"
        "Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; "
        "connect-src 'self'; worker-src 'self'; media-src 'self' blob:; img-src 'self' data:; "
        "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'\r\n\r\n",
        status,reason,type,n,codec?"Content-Encoding: gzip\r\n":"",route_header);
    return len>0 && len<(int)sizeof(h) && send_all(c,h,len);
}
static void message(Conn c,int status,const char *reason,const char *text){
    int n=(int)strlen(text);if(headers(c,status,reason,"text/plain; charset=utf-8",n,NULL,NULL))send_all(c,text,n);
}
/* Only origin-form requests from this instance's exact loopback authority
   are accepted. A cross-origin form cannot set the custom action header. */
static int header_value(const char *line,const char *key,char *dest,size_t cap) {
    size_t k=strlen(key);int found=0;dest[0]=0;
    while(*line){
        const char *e=strstr(line,"\r\n");if(!e||e==line)break;
        if((size_t)(e-line)>k && !text_cmp(line,key,k) && line[k]==':'){
            const char *s=line+k+1;while(s<e&&(*s==' '||*s=='\t'))s++;
            const char *end=e;while(end>s&&(end[-1]==' '||end[-1]=='\t'))end--;
            if(found||(size_t)(end-s)>=cap)return -1;
            memcpy(dest,s,(size_t)(end-s));dest[end-s]=0;found=1;
        }line=e+2;
    }return found;
}
static int valid_url(const char *url,int catalog){
    if(strncmp(url,"https://",8))return 0;
    const char *host=url+8,*q=host;
    while(*q && *q!='/' && *q!='?' && *q!='#'){if(*q=='@')return 0;q++;}
    size_t n=(size_t)(q-host);if(!n||n>300)return 0;
    for(const unsigned char *p=(const unsigned char*)url;*p;p++){
        if(*p<33||*p>=127||*p=='"'||*p=='\\'||*p=='<'||*p=='>')return 0;
    }
    if(catalog){
        const char *apple="https://itunes.apple.com/lookup?",*spot="https://open.spotify.com/oembed?";
        return !strncmp(url,apple,strlen(apple))||!strncmp(url,spot,strlen(spot));
    }
    const char *pages[]={"open.spotify.com","music.apple.com","itunes.apple.com","spotify.link","spotify.app.link","apple.co"};
    for(size_t i=0;i<sizeof(pages)/sizeof(pages[0]);i++)if(n==strlen(pages[i])&&!text_cmp(host,pages[i],n))return 0;
    return 1;
}
/* Proxy settings arrive as X-Proxy-* headers on every local request. A bare
   scheme + authority only: no userinfo, path, query or fragment, since
   credentials travel in their own fields. */
static int proxy_url_ok(const char *u) {
    const char *schemes[]={"http://","https://","socks5://","socks5h://"};
    const char *rest=NULL;
    for(size_t i=0;i<sizeof(schemes)/sizeof(schemes[0]);i++){
        size_t n=strlen(schemes[i]);
        if(!strncmp(u,schemes[i],n)){rest=u+n;break;}
    }
    if(!rest||!*rest)return 0;
    size_t length=strlen(rest);
    if(length&&rest[length-1]=='/')length--;
    if(!length)return 0;
    for(const char *p=u;*p;p++){
        unsigned char c=(unsigned char)*p;
        if(c<33||c>=127||c=='"'||c=='\\')return 0;
    }
    for(size_t i=0;i<length;i++)if(rest[i]=='@'||rest[i]=='/'||rest[i]=='?'||rest[i]=='#')return 0;
    return 1;
}
static int proxy_cred_ok(const char *s) {
    for(const char *p=s;*p;p++){
        unsigned char c=(unsigned char)*p;
        if(c<33||c>=127||c=='"'||c=='\\')return 0;
    }
    return 1;
}
/* Reads the proxy headers into caller-owned buffers. Returns 1 on success
   (proxy.url is NULL when the proxy is not enabled) and 0 when the headers
   are malformed; callers reject the request in that case so a broken proxy
   setting fails closed instead of fetching directly. prefix is "" for the
   first proxy and "Second-" for the optional second proxy. */
static int parse_proxy_headers(const char *lines,const char *prefix,struct Proxy *proxy,char *url,size_t urlCap,char *user,size_t userCap,char *pass,size_t passCap) {
    char enabled_name[48],url_name[48],user_name[48],pass_name[48],enabled[8];
    if(format_text(enabled_name,sizeof(enabled_name),"X-Proxy-%sEnabled",prefix)<=0||
       format_text(url_name,sizeof(url_name),"X-Proxy-%sUrl",prefix)<=0||
       format_text(user_name,sizeof(user_name),"X-Proxy-%sUser",prefix)<=0||
       format_text(pass_name,sizeof(pass_name),"X-Proxy-%sPass",prefix)<=0)return 0;
    int has=header_value(lines,enabled_name,enabled,sizeof(enabled));
    proxy->url=NULL;proxy->user=NULL;proxy->pass=NULL;
    if(has<0)return 0;
    if(has==0)return 1;
    if(strcmp(enabled,"1"))return 0;
    if(header_value(lines,url_name,url,urlCap)!=1||!proxy_url_ok(url))return 0;
    if(header_value(lines,user_name,user,userCap)<0||
       header_value(lines,pass_name,pass,passCap)<0)return 0;
    if(!proxy_cred_ok(user)||!proxy_cred_ok(pass)||strchr(user,':'))return 0;
    proxy->url=url;proxy->user=user;proxy->pass=pass;
    return 1;
}
static void send_staged(Conn c,FILE *file,int n,int catalog,const char *route){
    if(headers(c,200,"OK",catalog?"application/json":"application/octet-stream",n,NULL,route)){
        char buffer[32768];int remaining=n;
        while(remaining>0){int count=remaining<(int)sizeof(buffer)?remaining:(int)sizeof(buffer);
            int got=(int)fread(buffer,1,count,file);if(!got||!send_all(c,buffer,got))break;remaining-=got;}
    }
    fclose(file);
}
/* Route ids: 0 = direct, 1 = first proxy, 2 = second proxy. The second
   proxy is tried only after the first proxy fails and before the direct
   backup route. */
static void file_response(Conn c,const char *url,int catalog,const struct Proxy *proxy,const struct Proxy *second,int backup){
    const int proxied=proxy&&proxy->url;
    const int second_on=proxied&&second&&second->url;
    int order[3],count=0;
    if(proxied){
        if(backup&&take_direct_first()){
            order[count++]=0;order[count++]=1;
            if(second_on)order[count++]=2;
        }else{
            order[count++]=1;
            if(second_on)order[count++]=2;
            if(backup)order[count++]=0;
        }
    }else order[count++]=0;
    FILE *file=NULL;int n=0,http=0,reason=0,used_direct=0;
    for(int i=0;i<count;i++){
        const struct Proxy *p=order[i]==1?proxy:order[i]==2?second:NULL;
        reason=fetch_file(c,url,catalog?JSON_LIMIT:AUDIO_LIMIT,catalog,p,&file,&n,&http);
        if(!reason){
            used_direct=order[i]==0&&proxied;
            if(proxied)remember_route(order[0]==0,used_direct);
            send_staged(c,file,n,catalog,used_direct?"direct":(order[i]==2?"second":NULL));
            return;
        }
        if(reason!=1||http==404||http==410||i+1>=count)break;
    }
    if(reason){
        if(reason==3)return;
        if(reason==2)message(c,413,"Too Large",catalog?"The catalog reply is too large.":"This file exceeds the 256 MiB import limit.");
        else if(reason==4)message(c,503,"Transfer Unavailable","The system HTTPS downloader could not start. On Windows, check that System32 contains curl.exe. Local files still work.");
        else if(reason==5)message(c,507,"Temp File Error","A temporary file could not be created or read. Check free disk space and retry.");
        else if(http==401||http==403)message(c,502,"Access Denied","The source denied the download. Use a current direct download URL or add a local file.");
        else if(http==404||http==410)message(c,502,"Source Missing","The download link is missing or expired.");
        else if(http==206)message(c,502,"Partial Source","The source only returned a partial recording. Use a full-file download URL.");
        else message(c,502,"Incomplete Transfer","The source did not return a complete download. Check the link, connection and file permissions, then retry.");
        return;
    }
}
/* Fetches a small test URL through the configured proxy and reports only
   success or failure; the fetched body is discarded. */
static void proxy_test_response(Conn c,const char *url,const struct Proxy *proxy){
    FILE *file=NULL;int n=0,http=0,reason=fetch_file(c,url,JSON_LIMIT,1,proxy,&file,&n,&http);
    if(reason){
        if(reason==2)message(c,413,"Too Large","The test reply is too large.");
        else if(reason==4)message(c,503,"Transfer Unavailable","The system HTTPS downloader could not start. On Windows, check that System32 contains curl.exe.");
        else if(reason==5)message(c,507,"Temp File Error","A temporary file could not be created or read. Check free disk space and retry.");
        else if(http==401||http==403)message(c,502,"Access Denied","The proxy or the test address denied the request.");
        else message(c,502,"Proxy Test Failed","The test address could not be reached through the proxy. Check the proxy URL and credentials.");
        return;
    }
    fclose(file);
    message(c,200,"OK","Proxy OK");
}

static int youtube_video_url(const char *url) {
    static const char prefix[]="https://www.youtube.com/watch?v=";
    if(strncmp(url,prefix,sizeof(prefix)-1)||strlen(url)!=(sizeof(prefix)-1)+11)return 0;
    for(const char *p=url+sizeof(prefix)-1;*p;p++){
        unsigned char ch=(unsigned char)*p;
        if(!isalnum(ch)&&ch!='_'&&ch!='-')return 0;
    }
    return 1;
}
static const char *json_ws(const char *p){while(*p==' '||*p=='\t'||*p=='\r'||*p=='\n')p++;return p;}
static const char *json_string_end(const char *p){
    if(*p!='"')return NULL;
    for(p++;*p;p++){
        if(*p=='"')return p+1;
        if(*p=='\\'){if(!p[1])return NULL;p++;}
        else if((unsigned char)*p<32)return NULL;
    }
    return NULL;
}
static const char *json_value_end(const char *p){
    p=json_ws(p);
    if(*p=='"')return json_string_end(p);
    if(*p=='{'||*p=='['){
        char stack[128];int depth=0;
        do{
            if(*p=='{'||*p=='['){if(depth>=(int)sizeof(stack))return NULL;stack[depth++]=*p=='{'?'}':']';p++;}
            else if(*p=='"' ){p=json_string_end(p);if(!p)return NULL;}
            else if(*p=='}'||*p==']'){if(!depth||*p!=stack[depth-1])return NULL;depth--;p++;}
            else p++;
        }while(*p&&depth);
        return depth?NULL:p;
    }
    while(*p&&*p!=','&&*p!='}'&&*p!=']'&&*p!=' '&&*p!='\t'&&*p!='\r'&&*p!='\n')p++;
    return p;
}
static int json_field(const char *object,const char *name,const char **value,size_t *length){
    const char *p=json_ws(object);if(*p++!='{')return 0;
    for(;;){
        p=json_ws(p);if(*p=='}')return 0;
        const char *key=p,*key_end=json_string_end(key);if(!key_end)return 0;
        p=json_ws(key_end);if(*p++!=':')return 0;p=json_ws(p);
        const char *end=json_value_end(p);if(!end)return 0;
        size_t key_len=(size_t)(key_end-key-2);
        if(strlen(name)==key_len&&!memcmp(key+1,name,key_len)){
            *value=p;*length=(size_t)(end-p);return 1;
        }
        p=json_ws(end);if(*p==','){p++;continue;}if(*p=='}')return 0;return 0;
    }
}
static int youtube_id(const char *raw,size_t n,char out[12]){
    if(n!=13||raw[0]!='"'||raw[12]!='"')return 0;
    for(int i=0;i<11;i++){
        unsigned char ch=(unsigned char)raw[i+1];
        if(!isalnum(ch)&&ch!='_'&&ch!='-')return 0;
        out[i]=(char)ch;
    }out[11]=0;return 1;
}
static void youtube_search_response(Conn c,const char *query,const struct Proxy *proxy,const struct Proxy *second,int backup,const char *cookies){
    size_t query_len=strlen(query);
    if(!query_len||query_len>700){message(c,400,"Bad Request","Enter a track title to search YouTube.");return;}
    for(const unsigned char *p=(const unsigned char *)query;*p;p++){
        if(*p<32||*p==127){message(c,400,"Bad Request","The YouTube search text contains invalid characters.");return;}
    }
    char *raw=malloc(1024*1024+1);char *safe=malloc(128*1024);
    if(!raw||!safe){free(raw);free(safe);message(c,507,"Temp File Error","Not enough memory to prepare the YouTube search.");return;}
    /* Route order: first proxy, then the optional second proxy, then the
       direct backup route when it is on. After a direct success, later
       searches try direct first for a few requests (see take_direct_first). */
    const int proxied=proxy&&proxy->url;
    const int second_on=proxied&&second&&second->url;
    const int backup_on=backup&&proxied;
    const int direct_first=backup_on&&take_direct_first();
    const struct Proxy *routes[3];const char *labels[3];int route_count=0;
    if(proxied){
        if(direct_first){routes[route_count]=NULL;labels[route_count]="direct";route_count++;}
        routes[route_count]=proxy;labels[route_count]=NULL;route_count++;
        if(second_on){routes[route_count]=second;labels[route_count]="second";route_count++;}
        if(!direct_first&&backup_on){routes[route_count]=NULL;labels[route_count]="direct";route_count++;}
    }else{routes[route_count]=NULL;labels[route_count]=NULL;route_count=1;}
    size_t raw_len=0;int result=2,used_direct=0;const char *route=NULL;
    for(int attempt=0;attempt<route_count;attempt++){
        raw_len=0;
        result=ytdlp_search(query,routes[attempt],cookies,raw,1024*1024+1,&raw_len);
        if(!result){
            route=labels[attempt];
            used_direct=route&&!strcmp(route,"direct");
            break;
        }
        if(result!=2||attempt+1>=route_count)break;
    }
    if(proxied)remember_route(direct_first,used_direct);
    if(result){
        free(raw);free(safe);
        if(result==1)message(c,503,"yt-dlp Required","yt-dlp was not found on PATH. Install yt-dlp to search or download YouTube matches.");
        else if(result==3)message(c,502,"Search Too Large","The YouTube search response exceeded its size limit.");
        else if(result==4)message(c,507,"Temp File Error","A temporary file could not be created or read.");
        else if(proxied&&backup_on&&second_on)message(c,502,"YouTube Search Failed","YouTube search failed through the configured proxy, the second proxy and the direct backup route.");
        else if(proxied&&backup_on)message(c,502,"YouTube Search Failed","YouTube search failed through the configured proxy and the direct backup route.");
        else if(proxied&&second_on)message(c,502,"YouTube Search Failed","YouTube search failed through the configured proxy and the second proxy. Trackport did not connect directly.");
        else if(proxied)message(c,502,"Proxy Search Failed","YouTube search failed through the configured proxy. Trackport did not connect directly.");
        else message(c,502,"YouTube Search Failed","YouTube search failed. Check yt-dlp and the network connection, then retry.");
        return;
    }
    size_t used=0;const char *line=raw,*limit=raw+raw_len;
    while(line<limit){
        const char *end=memchr(line,'\n',(size_t)(limit-line));if(!end)end=limit;
        size_t line_len=(size_t)(end-line);
        if(line_len&&line[line_len-1]=='\r')line_len--;
        char *row=(char *)line;char saved=row[line_len];row[line_len]=0;
        char id[12];const char *idv,*title,*channel,*duration;size_t idn,titlen,channeln,durationn;
        channel=NULL;
        if(line_len&&json_field(line,"id",&idv,&idn)&&youtube_id(idv,idn,id)&&
           json_field(line,"title",&title,&titlen)){
            if(!json_field(line,"channel",&channel,&channeln))
                json_field(line,"uploader",&channel,&channeln);
            if(!channel){channel="\"Unknown channel\"";channeln=strlen(channel);}
            if(!json_field(line,"duration",&duration,&durationn)){duration="null";durationn=4;}
            int n=format_text(safe+used,128*1024-used,
                "{\"id\":\"%s\",\"title\":%.*s,\"channel\":%.*s,\"duration\":%.*s}\n",
                id,(int)titlen,title,(int)channeln,channel,(int)durationn,duration);
            if(n<=0||n>=(int)(128*1024-used)){used=0;break;}used+=(size_t)n;
        }
        row[line_len]=saved;
        line=end<limit?end+1:limit;
    }
    free(raw);
    if(!used){free(safe);message(c,200,"OK","");return;}
    if(headers(c,200,"OK","application/x-ndjson; charset=utf-8",(int)used,NULL,route))send_all(c,safe,(int)used);
    free(safe);
}
static void youtube_audio_response(Conn c,const char *watch_url,const struct Proxy *proxy,const struct Proxy *second,int backup,const char *cookies){
    char *stream=malloc(URL_CAP+1);if(!stream){message(c,507,"Temp File Error","Not enough memory to resolve the YouTube audio.");return;}
    const int proxied=proxy&&proxy->url;
    const int second_on=proxied&&second&&second->url;
    const int backup_on=backup&&proxied;
    /* Route order: first proxy, optional second proxy, then the direct backup
       route when it is on. Each try resolves the stream again for its own
       route, since YouTube ties a stream URL to the address that asked. */
    const int direct_first=backup_on&&take_direct_first();
    const struct Proxy *routes[3];const char *labels[3];int route_count=0;
    if(proxied){
        if(direct_first){routes[route_count]=NULL;labels[route_count]="direct";route_count++;}
        routes[route_count]=proxy;labels[route_count]=NULL;route_count++;
        if(second_on){routes[route_count]=second;labels[route_count]="second";route_count++;}
        if(!direct_first&&backup_on){routes[route_count]=NULL;labels[route_count]="direct";route_count++;}
    }else{routes[route_count]=NULL;labels[route_count]=NULL;route_count=1;}
    int used_direct=0,result=2,reason=0,http=0,n=0;
    FILE *file=NULL;
    for(int attempt=0;attempt<route_count;attempt++){
        const struct Proxy *p=routes[attempt];const char *label=labels[attempt];
        size_t length=0;stream[0]=0;
        result=ytdlp_resolve(watch_url,p,cookies,stream,URL_CAP+1,&length);
        if(result){
            if(result==2&&attempt+1<route_count)continue;
            break;
        }
        if(!valid_url(stream,0)){result=5;break;}
        reason=fetch_file(c,stream,AUDIO_LIMIT,0,p,&file,&n,&http);
        if(!reason){
            used_direct=label&&!strcmp(label,"direct");
            if(proxied)remember_route(direct_first,used_direct);
            send_staged(c,file,n,0,label);
            free(stream);return;
        }
        if(reason==1&&http!=404&&http!=410&&attempt+1<route_count)continue;
        break;
    }
    free(stream);
    if(result==1)message(c,503,"yt-dlp Required","yt-dlp was not found on PATH. Install yt-dlp to search or download YouTube matches.");
    else if(result==3)message(c,502,"Stream URL Too Large","The resolved audio URL exceeded its size limit.");
    else if(result==4)message(c,507,"Temp File Error","A temporary file could not be created or read.");
    else if(result==5)message(c,502,"Invalid Stream URL","yt-dlp did not return a valid HTTPS audio stream.");
    else if(reason){
        if(reason==3)return;
        if(reason==2)message(c,413,"Too Large","This file exceeds the 256 MiB import limit.");
        else if(reason==4)message(c,503,"Transfer Unavailable","The system HTTPS downloader could not start. On Windows, check that System32 contains curl.exe. Local files still work.");
        else if(reason==5)message(c,507,"Temp File Error","A temporary file could not be created or read. Check free disk space and retry.");
        else if(http==401||http==403)message(c,502,"Access Denied","YouTube denied the audio download.");
        else if(http==404||http==410)message(c,502,"Source Missing","The download link is missing or expired.");
        else if(http==206)message(c,502,"Partial Source","The source only returned a partial recording.");
        else message(c,502,"Incomplete Transfer","The source did not return a complete download. Check the connection and retry.");
    }
    else if(proxied&&backup&&second_on)message(c,502,"YouTube Resolution Failed","YouTube stream resolution failed through the configured proxy, the second proxy and the direct backup route.");
    else if(proxied&&backup)message(c,502,"YouTube Resolution Failed","YouTube stream resolution failed through the configured proxy and the direct backup route.");
    else if(proxied&&second_on)message(c,502,"Proxy Resolution Failed","YouTube stream resolution failed through the configured proxy and the second proxy. Trackport did not connect directly.");
    else if(proxied)message(c,502,"Proxy Resolution Failed","YouTube stream resolution failed through the configured proxy. Trackport did not connect directly.");
    else message(c,502,"YouTube Resolution Failed","yt-dlp could not resolve this YouTube match. Choose another result or retry.");
}

static void serve(Conn c){
    char data[REQUEST_CAP+1],method[12],path[500],ver[12],host[80],actual_origin[100],action[8],length[32],te[64];
    int used=0;char *split=NULL;
    while(used<REQUEST_CAP && !split){
        int n=recv(c,data+used,REQUEST_CAP-used,0);if(n<=0)return;used+=n;data[used]=0;split=strstr(data,"\r\n\r\n");
    }
    if(!split){message(c,431,"Headers Too Large","The request headers are too large.");return;}
    const int header_end=(int)(split-data)+4;
    if(memchr(data,0,header_end)){message(c,400,"Bad Request","Invalid request.");return;}
    char *first=strstr(data,"\r\n");if(!first)return;
    *first=0;
    if(sscanf(data,"%11s %499s %11s",method,path,ver)!=3||strcmp(ver,"HTTP/1.1")){message(c,400,"Bad Request","Invalid request.");return;}
    const char *lines=first+2;
    if(header_value(lines,"Host",host,sizeof(host))!=1||strcmp(host,authority)){message(c,403,"Forbidden","Use the address printed by Trackport.");return;}
    if(!strcmp(method,"GET")||!strcmp(method,"HEAD")){
        const char *route=!strcmp(path,"/")?"/index.html":path;
        for(int i=0;i<asset_count;i++){
            const struct Asset *a=&assets[i];
            if(!strcmp(route,a->route)){if(headers(c,200,"OK",a->mime,a->size,"gzip",NULL)&&!strcmp(method,"GET"))send_all(c,a->data,a->size);return;}
        }message(c,404,"Not Found","This page could not be found.");return;
    }
    if(strcmp(method,"POST")){message(c,405,"Method Not Allowed","Unsupported request method.");return;}
    if(header_value(lines,"Origin",actual_origin,sizeof(actual_origin))!=1||strcmp(actual_origin,origin)||
       header_value(lines,"X-Trackport",action,sizeof(action))!=1||strcmp(action,"1")){
        message(c,403,"Forbidden","Open the app in its original local tab.");return;
    }
    if(header_value(lines,"Transfer-Encoding",te,sizeof(te))!=0||
       header_value(lines,"Content-Length",length,sizeof(length))!=1||!length[0]){
        message(c,400,"Bad Request","A fixed request length is required.");return;
    }
    for(char *p=length;*p;p++)if(!isdigit((unsigned char)*p)){message(c,400,"Bad Request","Invalid request length.");return;}
    const int cookies_action=!strcmp(path,"/api/cookies");
    const int body_limit=cookies_action?COOKIES_LIMIT:URL_CAP;
    if(strlen(length)>7||strtoul(length,NULL,10)>(unsigned long)body_limit){
        message(c,413,"Too Large",cookies_action?"The cookies file is too large. Use a file up to 256 KiB.":"The download URL is too long.");return;
    }
    const int expects=atoi(length);
    if(cookies_action){
        char *body=malloc((size_t)expects+1);
        if(!body){message(c,507,"Temp File Error","Not enough memory to store the cookies file.");return;}
        int have=used-header_end;if(have>expects)have=expects;
        memcpy(body,data+header_end,(size_t)have);
        while(have<expects){int got=recv(c,body+have,expects-have,0);if(got<=0){free(body);return;}have+=got;}
        body[expects]=0;
        if(expects&&memchr(body,0,(size_t)expects)){
            free(body);message(c,400,"Bad Request","The cookies file must be plain text.");return;
        }
        if(!expects){
            forget_cookies();free(body);
            message(c,200,"OK","Cookies removed.");return;
        }
        if(!cookies_format_ok(body,(size_t)expects)){
            free(body);message(c,400,"Bad Request","The cookies file is not in Netscape cookies.txt format. Export cookies from your browser as a cookies.txt file.");return;
        }
        if(!store_cookies(body,(size_t)expects)){
            free(body);message(c,507,"Temp File Error","The cookies file could not be saved in a temporary file.");return;
        }
        free(body);
        message(c,200,"OK","Cookies file loaded. Trackport uses it for YouTube requests in this session.");return;
    }
    char url[URL_CAP+1];int have=used-header_end;if(have>expects)have=expects;
    memcpy(url,data+header_end,have);
    while(have<expects){int got=recv(c,url+have,expects-have,0);if(got<=0)return;have+=got;}url[expects]=0;
    if(memchr(url,0,expects)){message(c,400,"Bad Request","Invalid URL.");return;}
    if(!strcmp(path,"/api/quit")){forget_cookies();message(c,200,"OK","Session ended.");ADD(&stopping,1);return;}
    const int catalog=!strcmp(path,"/api/catalog");
    const int test=!strcmp(path,"/api/proxy-test");
    const int youtube_search=!strcmp(path,"/api/youtube-search");
    if(!catalog&&!test&&!youtube_search&&strcmp(path,"/api/audio")){message(c,404,"Not Found","Unknown action.");return;}
    struct Proxy proxy,second;char proxyUrl[512],proxyUser[128],proxyPass[128];
    char secondUrl[512],secondUser[128],secondPass[128];
    if(!parse_proxy_headers(lines,"", &proxy,proxyUrl,sizeof(proxyUrl),proxyUser,sizeof(proxyUser),proxyPass,sizeof(proxyPass))){
        message(c,400,"Bad Request","Invalid proxy setting.");return;
    }
    if(!parse_proxy_headers(lines,"Second-", &second,secondUrl,sizeof(secondUrl),secondUser,sizeof(secondUser),secondPass,sizeof(secondPass))){
        message(c,400,"Bad Request","Invalid second proxy setting.");return;
    }
    note_proxy_settings(&proxy,&second);
    char backupHeader[16];int backupResult=header_value(lines,"X-Trackport-Backup-Route",backupHeader,sizeof(backupHeader));
    if(backupResult<0||(backupResult&&strcmp(backupHeader,"direct"))){
        message(c,400,"Bad Request","Invalid backup route setting.");return;}
    const int backup=backupResult==1;
    char cookieHeader[8];int cookieResult=header_value(lines,"X-Trackport-Cookies",cookieHeader,sizeof(cookieHeader));
    if(cookieResult<0||(cookieResult==1&&strcmp(cookieHeader,"on"))){
        message(c,400,"Bad Request","Invalid cookies setting.");return;}
    const int cookies_on=cookieResult==1;
    if(youtube_search){
        char cookieFile[1024];const char *cookie=NULL;
        if(cookies_on){
            if(!current_cookie_file(cookieFile,sizeof(cookieFile))){message(c,400,"Cookies Not Loaded","The cookies file is not loaded. Choose the cookies file again.");return;}
            cookie=cookieFile;
        }
        youtube_search_response(c,url,&proxy,&second,backup,cookie);return;
    }
    if(test){
        if(!proxy.url){message(c,400,"Bad Request","Enable the proxy first.");return;}
        if(!valid_url(url,0)){message(c,400,"Bad Request","Enter a valid HTTPS test URL.");return;}
        proxy_test_response(c,url,&proxy);
        return;
    }
    if(!catalog&&youtube_video_url(url)){
        char cookieFile[1024];const char *cookie=NULL;
        if(cookies_on){
            if(!current_cookie_file(cookieFile,sizeof(cookieFile))){message(c,400,"Cookies Not Loaded","The cookies file is not loaded. Choose the cookies file again.");return;}
            cookie=cookieFile;
        }
        youtube_audio_response(c,url,&proxy,&second,backup,cookie);return;
    }
    if(!valid_url(url,catalog)){message(c,400,"Bad Request","Enter a valid direct HTTPS download URL, or use the Track link tab.");return;}
    file_response(c,url,catalog,&proxy,&second,backup);
}
static void handle(Conn c){serve(c);ADD(&workers,-1);}
int main(int argc,char **argv){
    /* Keep a searchable feature contract in the native executable. */
    if(trackport_feature_markers[0]!='X')return 2;
    int browser=1;
    if(argc==2&&!strcmp(argv[1],"--no-browser"))browser=0;
    else if(argc>1){puts("Usage: Trackport [--no-browser]");return 2;}
    if(!platform_start()){fputs("Unable to initialize the local network interface.\n",stderr);return 1;}
    Conn s=socket(AF_INET,SOCK_STREAM,IPPROTO_TCP);struct sockaddr_in addr;
    if(s==INVALID_CONN)return 1;
    secure_socket(s);memset(&addr,0,sizeof(addr));addr.sin_family=AF_INET;addr.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
    SockLen size=sizeof(addr);
    if(bind(s,(struct sockaddr *)&addr,sizeof(addr))||listen(s,16)||getsockname(s,(struct sockaddr *)&addr,&size)){
        fputs("Trackport could not open a local listening port.\n",stderr);close_conn(s);return 1;}
    format_text(authority,sizeof(authority),"127.0.0.1:%u",(unsigned)ntohs(addr.sin_port));
    format_text(origin,sizeof(origin),"http://%s",authority);
    printf("Trackport - MP3 export\n\nOpen %s/ in a current browser.\n\nKeep this window open while working. Use End session in the app when finished.\n",origin);fflush(stdout);
    if(browser)open_browser(origin);
    while(!VALUE(&stopping)){
        fd_set set;struct timeval pause={0,250000};FD_ZERO(&set);FD_SET(s,&set);
#ifdef _WIN32
        int n=select(0,&set,NULL,NULL,&pause);
#else
        int n=select(s+1,&set,NULL,NULL,&pause);
#endif
        if(n<=0)continue;
        Conn c=accept(s,NULL,NULL);if(c==INVALID_CONN)continue;secure_socket(c);socket_deadlines(c);
        if(ADD(&workers,1)>=16){ADD(&workers,-1);close_conn(c);continue;}
        if(!start_worker(c,handle)){ADD(&workers,-1);close_conn(c);}
    }
    close_conn(s);cookie_file_discard();return 0;
}
