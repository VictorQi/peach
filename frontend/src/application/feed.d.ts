/** 新作卡的封面片段：本地封面、经 `/cover-image` 取的官方封面，或「抓取中」「无封面」占位。 */
export declare function feedNewCoverHtml(item: Record<string, unknown>): string;
/** 新作卡：番号与片名，不带版次与画质徽章——新作还没入库，没有文件可判。 */
export declare function feedNewCardHtml(item: Record<string, unknown>): string;
/** 资料页首屏根据已知的实体形状预留新作行。 */
export declare function installFeed13(): void;
export declare function loadEntityShapes(): Promise<Map<string, string[]> | null | undefined>;
export declare const feedState: {
  hasEntityPart(kind: string, name: string, part: string): boolean;
  feedNewSkeletonHtml?: () => string;
  [key: string]: unknown;
};
