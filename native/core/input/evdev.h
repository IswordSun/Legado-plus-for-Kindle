#ifndef KL_CORE_EVDEV_DISCOVERY_H
#define KL_CORE_EVDEV_DISCOVERY_H
/* Capability discovery is read-only. No grabs, writes or event reads here. */
#include <linux/input.h>
#include <sys/ioctl.h>
#include <fcntl.h>
#include <unistd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define KL_CORE_BITS(n) (((n)+8*sizeof(unsigned long))/(8*sizeof(unsigned long)))
static int kl_core_has_bit(const unsigned long *bits,unsigned n){return !!(bits[n/(8*sizeof(unsigned long))]&(1UL<<(n%(8*sizeof(unsigned long)))));}
#ifdef KL_CORE_KOBO_SAGE
/* This Sage's combined Elan node advertises PEN on its finger Type B node.
   Keep the exception bound to its measured name, axes and ten-slot contract;
   a pen-only/different digitizer must still be rejected. No device writes. */
static int kl_core_evdev_sage_combined_touch(int fd,const unsigned long *abs,const unsigned long *keys){
 if(!kl_core_has_bit(keys,BTN_TOUCH)||!kl_core_has_bit(abs,ABS_MT_POSITION_X)||
    !kl_core_has_bit(abs,ABS_MT_POSITION_Y)||!kl_core_has_bit(abs,ABS_MT_TRACKING_ID)||
    !kl_core_has_bit(abs,ABS_MT_SLOT))return 0;
 char name[128]={0};struct input_absinfo x,y,slot;
 return ioctl(fd,EVIOCGNAME(sizeof(name)-1),name)>=0&&!strcmp(name,"Elan Touchscreen")&&
     ioctl(fd,EVIOCGABS(ABS_MT_POSITION_X),&x)>=0&&x.minimum==0&&x.maximum==1919&&
     ioctl(fd,EVIOCGABS(ABS_MT_POSITION_Y),&y)>=0&&y.minimum==0&&y.maximum==1439&&
     ioctl(fd,EVIOCGABS(ABS_MT_SLOT),&slot)>=0&&slot.minimum==0&&slot.maximum==9;
}
#endif
/* 0: Type B; 1: ABS_X/Y+BTN_TOUCH; 2: MT_X/Y+BTN_TOUCH (Snow);
   3: Type A with tracking IDs and BTN_TOUCH (Basic2019 cyttsp5). */
static int kl_core_evdev_touch(int fd,int *protocol,struct input_absinfo *x,struct input_absinfo *y){
 unsigned long abs[KL_CORE_BITS(ABS_MAX)]={0},keys[KL_CORE_BITS(KEY_MAX)]={0};
 if(ioctl(fd,EVIOCGBIT(EV_ABS,sizeof(abs)),abs)<0)return -1;
 (void)ioctl(fd,EVIOCGBIT(EV_KEY,sizeof(keys)),keys);
 int type_a=kl_core_has_bit(keys,BTN_TOUCH)&&kl_core_has_bit(keys,BTN_TOOL_FINGER)&&
     kl_core_has_bit(abs,ABS_MT_POSITION_X)&&kl_core_has_bit(abs,ABS_MT_POSITION_Y)&&
     kl_core_has_bit(abs,ABS_MT_TRACKING_ID)&&!kl_core_has_bit(abs,ABS_MT_SLOT);
 /* Basic2019's cyttsp5 finger node also advertises PEN. Its complete Type A
    finger contract is distinct from a pen-only digitizer. */
 if(kl_core_has_bit(keys,BTN_TOOL_RUBBER))return -1;
 if(kl_core_has_bit(keys,BTN_TOOL_PEN)&&!type_a){
#ifdef KL_CORE_KOBO_SAGE
  if(!kl_core_evdev_sage_combined_touch(fd,abs,keys))return -1;
#else
  return -1;
#endif
 }
 int a,b;
 if(kl_core_has_bit(abs,ABS_MT_POSITION_X)&&kl_core_has_bit(abs,ABS_MT_POSITION_Y)&&kl_core_has_bit(abs,ABS_MT_SLOT)&&kl_core_has_bit(abs,ABS_MT_TRACKING_ID)){
  *protocol=0;a=ABS_MT_POSITION_X;b=ABS_MT_POSITION_Y;
 }else if(type_a){
  *protocol=3;a=ABS_MT_POSITION_X;b=ABS_MT_POSITION_Y;
 }else if(kl_core_has_bit(keys,BTN_TOUCH)&&!kl_core_has_bit(abs,ABS_MT_TRACKING_ID)){
  if(kl_core_has_bit(abs,ABS_MT_POSITION_X)&&kl_core_has_bit(abs,ABS_MT_POSITION_Y)){*protocol=2;a=ABS_MT_POSITION_X;b=ABS_MT_POSITION_Y;}
  else if(kl_core_has_bit(abs,ABS_X)&&kl_core_has_bit(abs,ABS_Y)){*protocol=1;a=ABS_X;b=ABS_Y;}
  else return -1;
 }else return -1;
 if(ioctl(fd,EVIOCGABS(a),x)<0||ioctl(fd,EVIOCGABS(b),y)<0||x->maximum<=x->minimum||y->maximum<=y->minimum)return -1;
 return 0;
}
static int kl_core_evdev_sysfs_has_ev(int index, unsigned long mask){
 char path[64],buf[64]={0};
 snprintf(path,sizeof(path),"/sys/class/input/event%d/device/capabilities/ev",index);
 int fd=open(path,O_RDONLY|O_CLOEXEC);
 if(fd<0)return 1;
 ssize_t n=read(fd,buf,sizeof(buf)-1);
 close(fd);
 if(n<=0)return 1;
 if(strchr(buf,' '))return 1;
 char *end=NULL;
 unsigned long v=strtoul(buf,&end,16);
 if(end==buf||(*end!='\0'&&*end!='\n'&&*end!='\r'))return 1;
 /* EV_KEY (1) and EV_ABS (3) always reside in word 0. */
 return (v&mask)!=0;
}
#ifndef KL_CORE_KOBO_SAGE
static int kl_core_evdev_is_removable(int fd) {
    struct input_id id = {0};
    return ioctl(fd, EVIOCGID, &id) == 0 &&
           (id.bustype == BUS_BLUETOOTH || id.bustype == BUS_USB);
}
#endif
static int kl_core_evdev_match_kind(int fd,int kind,int *protocol,struct input_absinfo *x,struct input_absinfo *y){
 unsigned long keys[KL_CORE_BITS(KEY_MAX)]={0};
 if(kind==0)return !kl_core_evdev_touch(fd,protocol,x,y);
 if(kind==3){
  unsigned long abs[KL_CORE_BITS(ABS_MAX)]={0};struct input_absinfo pressure;
  return ioctl(fd,EVIOCGBIT(EV_ABS,sizeof(abs)),abs)>=0&&kl_core_has_bit(abs,ABS_PRESSURE)&&
     ioctl(fd,EVIOCGBIT(EV_KEY,sizeof(keys)),keys)>=0&&
     !kl_core_has_bit(keys,BTN_TOUCH)&&!kl_core_has_bit(keys,BTN_TOOL_PEN)&&!kl_core_has_bit(keys,BTN_TOOL_RUBBER)&&
     ioctl(fd,EVIOCGABS(ABS_PRESSURE),&pressure)>=0&&pressure.minimum==15&&pressure.maximum==22;
 }
 if(ioctl(fd,EVIOCGBIT(EV_KEY,sizeof(keys)),keys)>=0){
#ifdef KL_CORE_KOBO_SAGE
  return kind==1?(kl_core_has_bit(keys,193)&&kl_core_has_bit(keys,194)):kl_core_has_bit(keys,KEY_POWER);
#else
  int pages=kl_core_has_bit(keys,KEY_PAGEUP)&&kl_core_has_bit(keys,KEY_PAGEDOWN);
  if(kind==1)return pages;
  if(!kl_core_has_bit(keys,KEY_POWER))return 0;
  /* A removable page controller may also advertise KEY_POWER. Never bind
     its second descriptor as the permanent wake button. */
  return !pages||!kl_core_evdev_is_removable(fd);
#endif
 }
 return 0;
}
static int kl_core_evdev_find(int kind,int *protocol,struct input_absinfo *x,struct input_absinfo *y){
 for(int i=0;i<32;i++){
  if(!kl_core_evdev_sysfs_has_ev(i,(1UL<<EV_KEY)|(1UL<<EV_ABS)))continue;
  char path[64];snprintf(path,sizeof(path),"/dev/input/event%d",i);
  int fd=open(path,O_RDONLY|O_NONBLOCK|O_CLOEXEC);if(fd<0)continue;
  if(kl_core_evdev_match_kind(fd,kind,protocol,x,y))return fd;
  close(fd);
 }
 return -1;
}
static void kl_core_evdev_open_all(int want_orient,int *fd_touch,int *protocol,struct input_absinfo *x,struct input_absinfo *y,
                                   int *fd_keys,int *fd_power,int *fd_orient,int idx[4]){
 *fd_touch=*fd_keys=*fd_power=*fd_orient=-1;
 idx[0]=idx[1]=idx[2]=idx[3]=-1;
 for(int i=0;i<32;i++){
  if(*fd_touch>=0&&*fd_keys>=0&&*fd_power>=0&&(!want_orient||*fd_orient>=0))break;
  if(!kl_core_evdev_sysfs_has_ev(i,(1UL<<EV_KEY)|(1UL<<EV_ABS)))continue;
  char path[64];snprintf(path,sizeof(path),"/dev/input/event%d",i);
  int fd=open(path,O_RDONLY|O_NONBLOCK|O_CLOEXEC);if(fd<0)continue;
  int adopted=0;
  int *slots[4]={fd_touch,fd_keys,fd_power,fd_orient};
  for(int k=0;k<4;k++){
   if(k==3&&!want_orient)continue;
   if(*slots[k]>=0)continue;
   if(kl_core_evdev_match_kind(fd,k,k==0?protocol:NULL,k==0?x:NULL,k==0?y:NULL)){
    int target=adopted?open(path,O_RDONLY|O_NONBLOCK|O_CLOEXEC):fd;
    if(target>=0){*slots[k]=target;idx[k]=i;if(!adopted)adopted=1;}
   }
  }
  if(!adopted)close(fd);
 }
}
#endif
