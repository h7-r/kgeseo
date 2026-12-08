/*
 * 디자인 확인용 미리보기 모드. 개발 빌드에서 주소에 ?preview=1 을 붙였을 때만 켜진다(운영 빌드에서는 늘 꺼져 있다).
 * 관리자 안에서 메뉴를 옮겨도(주소의 ?preview 가 빠져도) 새로고침 전까지 켜진 채로 둔다. ?preview=0 이면 끈다.
 */
let isRequested = false;

export function isPreviewActive(): boolean {
  if (!import.meta.env.DEV) return false;
  const value = new URLSearchParams(window.location.search).get("preview");
  if (value === "1") isRequested = true;
  else if (value === "0") isRequested = false;
  return isRequested;
}
