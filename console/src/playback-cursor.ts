// Native's PCM ledger carries exact fractional milliseconds across chunks.
function gcd(a: bigint, b: bigint): bigint {
  while (b) [a,b]=[b,a%b]
  return a
}
export class PlaybackCursor {
  private numerator=0n
  private denominator=1n
  private acknowledged=0
  // onended callbacks of adjacent tiny buffers can be dispatched out of
  // order; a later completed buffer proves the earlier scheduled PCM
  // completed. Never emit duplicate or regressive cumulative cursors.
  advanceAck(value:number):boolean {
    if(value<=this.acknowledged)return false
    this.acknowledged=value
    return true
  }
  append(frames:number, rate:number):number {
    if(!Number.isSafeInteger(frames)||frames<0||!Number.isSafeInteger(rate)||rate<=0)
      throw new Error('Invalid PCM cursor')
    const r=BigInt(rate)
    const g=gcd(this.denominator,r)
    this.numerator=this.numerator*(r/g)+BigInt(frames)*1000n*(this.denominator/g)
    this.denominator*=r/g
    const reduce=gcd(this.numerator,this.denominator)
    this.numerator/=reduce
    this.denominator/=reduce
    return Number(this.numerator/this.denominator)
  }
}
